"""Reaper: makes the job pipeline self-healing after crashes or restarts. Runs every minute."""

from __future__ import annotations

import logging
import shutil
import stat
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import delete, select, text, update

from studio.db.models import (
    Generation,
    GenerationAttempt,
    JobEvent,
    PipelineRun,
    PipelineStep,
    Post,
    PostStatus,
    RunStatus,
    StepKind,
    StepStatus,
)
from studio.db.session import session_scope
from studio.domain import fsm
from studio.domain.enums import AttemptStatus, ErrorClass, GenStatus
from studio.domain.posts import GOING
from studio.domain.removal import retry_purges
from studio.ops.backups import RESTORED
from studio.providers.common import results_root
from studio.storage.local import get_storage
from studio.worker.app import Q_MAINT, app
from studio.worker.tasks.generation import (
    PREPARE_TIMEOUT_S,
    SUBMIT_TIMEOUT_S,
    defer_ingest,
    defer_poll,
    defer_submit,
)
from studio.worker.tasks.pipeline import defer_advance
from studio.worker.tasks.posts import defer_post

log = logging.getLogger(__name__)

STALE_QUEUED = timedelta(seconds=60)
STALE_POLL = timedelta(minutes=2)
# longer than a submit can legitimately take, so a slow upload is never mistaken for a crashed worker
STUCK_SUBMIT = timedelta(seconds=PREPARE_TIMEOUT_S + SUBMIT_TIMEOUT_S + 120)
STALE_INGEST = timedelta(minutes=5)
STALE_RUN = timedelta(minutes=2)
# longer than a piece of a video takes to go to YouTube, and than the wait between looks at one that's there
STALE_POST = timedelta(minutes=10)
EVENT_RETENTION = timedelta(days=7)
ABANDONED_RENDER = timedelta(days=1)
# work files of an upload or a local op whose process was killed mid-way (a deploy, a crash): each removes its own
# when it ends, and none runs anywhere near this long
TEMP_LEFTOVER = timedelta(days=1)
# a synchronous provider's parked result (ResultStore): ingest copied it into the library long ago, and no job runs
# anywhere near this long (the longest route timeout is 2 h)
PARKED_RESULT = timedelta(days=2)
STOPPED_BY_RESTORE = ("stopped: the database was restored from a backup, and this may have been made since. Check what "
                      "you have, then retry only what's missing")


async def stop_restored_work() -> None:
    """Run before the queue starts. A database just put back from a dump (`backups.replace` marks it) still has the
    takes that waited and the runs that were going when it was dumped, and most were made and paid for since: stop
    them, so only what the user retries is paid for. Takes already at a provider are still followed to their result, and
    anything made since the restore (by an older version that doesn't look at the mark) is left alone. A video that was on
    its way to YouTube has most likely arrived since, so it isn't sent again either."""
    async with session_scope() as s:
        name, mark = (await s.execute(text(
            "SELECT datname, shobj_description(oid, 'pg_database') FROM pg_database "
            "WHERE datname = current_database()"))).one()
        if not (mark or "").startswith(RESTORED):
            return
        at = datetime.fromisoformat(mark.removeprefix(RESTORED))
        runs = (await s.execute(select(PipelineRun).where(  # not one retried or answered since
            PipelineRun.status == RunStatus.running, PipelineRun.updated_at < at).with_for_update())).scalars().all()
        for run in runs:
            run.status, run.error, run.finished_at = RunStatus.failed, STOPPED_BY_RESTORE, datetime.now(UTC)
            for step in (await s.execute(select(PipelineStep).where(  # its takes settle into theirs, as below
                    PipelineStep.run_id == run.id, PipelineStep.kind != StepKind.generate,
                    PipelineStep.status == StepStatus.running))).scalars():
                step.status, step.finished_at = StepStatus.canceled, run.finished_at
        takes = (await s.execute(select(Generation).where(Generation.status == GenStatus.queued,
                                                          Generation.created_at < at).with_for_update())).scalars().all()
        for gen in takes:
            await fsm.transition(s, gen, GenStatus.canceled, error=(ErrorClass.internal, STOPPED_BY_RESTORE))
        await s.execute(update(Post).where(Post.status == PostStatus.uploading, Post.created_at < at).values(
            status=PostStatus.unknown, session_url=None, note="it was on its way when the backup this studio was restored "
            "from was made; look in YouTube Studio before you post it again"))
        await s.execute(text(f'COMMENT ON DATABASE "{name}" IS NULL'))
    log.warning("this database was restored from a dump: stopped %d runs and %d waiting takes", len(runs), len(takes))


@app.periodic(cron="* * * * *")
@app.task(name="maint.reap", queue=Q_MAINT, queueing_lock="maint.reap")
async def maint_reap(timestamp: int) -> None:
    await reap(datetime.now(UTC))


async def reap(now: datetime) -> dict[str, int]:
    counts = {"resubmitted": 0, "repolled": 0, "unknown": 0, "reingested": 0, "runs": 0, "capped": 0, "posts": 0}
    async with session_scope() as s:
        # API committed `queued` but died before deferring, or a deferred job was lost
        queued = (await s.execute(select(Generation.id).where(
            Generation.status == GenStatus.queued, Generation.updated_at < now - STALE_QUEUED))).scalars().all()
        # Polls that should have happened by now
        polls = (await s.execute(select(GenerationAttempt.id).where(
            GenerationAttempt.status.in_([AttemptStatus.submitted, AttemptStatus.running]),
            GenerationAttempt.next_poll_at < now - STALE_POLL))).scalars().all()
        ingesting = (await s.execute(select(Generation.id).where(
            Generation.status == GenStatus.ingesting, Generation.updated_at < now - STALE_INGEST))).scalars().all()
        ingest_attempts = (await s.execute(select(GenerationAttempt.id).where(
            GenerationAttempt.generation_id.in_(ingesting),
            GenerationAttempt.status == AttemptStatus.succeeded))).scalars().all() if ingesting else []

        # Submit crashed after creating the attempt but before recording a provider job id: we can't
        # know whether the provider accepted it, so a human decides (never auto-resubmit paid work).
        stuck = (await s.execute(select(GenerationAttempt).where(
            GenerationAttempt.status == AttemptStatus.submitting,
            GenerationAttempt.provider_job_id.is_(None),
            GenerationAttempt.created_at < now - STUCK_SUBMIT).with_for_update())).scalars().all()
        for attempt in stuck:
            gen = await s.get(Generation, attempt.generation_id, with_for_update=True)
            attempt.status = AttemptStatus.unknown
            if gen and gen.status == GenStatus.submitting:
                await fsm.transition(s, gen, GenStatus.unknown, reason="worker stopped mid-submit",
                                     error=(ErrorClass.transient, "submit outcome unknown after a worker restart"))
                counts["unknown"] += 1

        # takes a cap stopped before 0.5 waited in blocked_budget, which nothing resumes: end them like the worker now
        # does at once (a run's step then fails with the reason)
        # shortcut: drop this once no take is left in blocked_budget (a release after the one that ships it)
        for gen in (await s.execute(select(Generation).where(
                Generation.status == GenStatus.blocked_budget).with_for_update())).scalars().all():
            await fsm.transition(s, gen, GenStatus.canceled, error=(
                ErrorClass.invalid_request, f"stopped by your spending limit: {gen.status_reason or 'over a cap'}"))
            counts["capped"] += 1

        # a run whose wake-up was lost (process died between commit and defer)
        runs = (await s.execute(select(PipelineRun.id).where(
            PipelineRun.status == RunStatus.running, PipelineRun.updated_at < now - STALE_RUN))).scalars().all()
        # a waiting run whose checkpoint was answered but whose wake-up was lost
        waiting = select(PipelineStep.id).where(PipelineStep.run_id == PipelineRun.id,
                                                PipelineStep.status == StepStatus.waiting)
        runs += (await s.execute(select(PipelineRun.id).where(
            PipelineRun.status == RunStatus.waiting, PipelineRun.updated_at < now - STALE_RUN,
            ~waiting.exists()))).scalars().all()
        # a run that ended (a step failed) while other takes rendered: settle the steps whose take has finished
        runs += (await s.execute(select(PipelineStep.run_id).distinct()
                                 .join(PipelineRun, PipelineRun.id == PipelineStep.run_id)
                                 .join(Generation, Generation.id == PipelineStep.generation_id)
                                 .where(PipelineRun.status.in_([RunStatus.failed, RunStatus.canceled]),
                                        PipelineStep.kind == StepKind.generate,
                                        PipelineStep.status == StepStatus.running,
                                        Generation.status.in_([GenStatus.succeeded, GenStatus.failed,
                                                               GenStatus.canceled])))).scalars().all()

        posts = (await s.execute(select(Post.id).where(
            Post.status.in_(GOING), Post.updated_at < now - STALE_POST))).scalars().all()

        await s.execute(delete(JobEvent).where(JobEvent.created_at < now - EVENT_RETENTION))
        # advances deferred while `defer_advance` still set a `run:` lock wait forever behind a killed worker's
        # `doing` one, and keep the run's queueing lock, so no new advance can queue
        # shortcut: drop this once no queued pipeline.advance job carries a lock (a release after the one that ships it)
        await s.execute(
            text(
                "UPDATE procrastinate_jobs SET lock = NULL WHERE task_name = 'pipeline.advance' "
                "AND lock IS NOT NULL AND status IN ('todo', 'doing')"
            )
        )

    for gid in queued:
        await defer_submit(gid)
        counts["resubmitted"] += 1
    for aid in polls:
        await defer_poll(aid)
        counts["repolled"] += 1
    for aid in ingest_attempts:
        await defer_ingest(aid)
        counts["reingested"] += 1
    for rid in runs:
        await defer_advance(rid)
        counts["runs"] += 1
    for pid in posts:
        await defer_post(pid)
        counts["posts"] += 1
    # frames of a 3D render that was never finished (the tab closed): `/finish` removes the rest
    tmp = get_storage().temp_dir()
    counts["renders"] = _sweep((tmp / "renders").glob("*"), now - ABANDONED_RENDER)
    counts["temp"] = _sweep((p for p in tmp.glob("*") if p.name != "renders"), now - TEMP_LEFTOVER, files=True)
    counts["parked_results"] = _sweep(results_root().glob("*/*"), now - PARKED_RESULT)
    counts["files_left"] = await retry_purges()
    if any(counts.values()):
        log.info("reaper: %s", counts)
    return counts


def _sweep(folders: Iterable[Path], before: datetime, *, files: bool = False) -> int:
    old = 0
    for d in folders:
        try:  # a fresh one may be discarded (a failed submit, a cancel) between listing and this
            st = d.stat()
        except FileNotFoundError:
            continue
        if st.st_mtime >= before.timestamp():
            continue
        if stat.S_ISDIR(st.st_mode):
            shutil.rmtree(d, ignore_errors=True)
            old += 1
        elif files and stat.S_ISREG(st.st_mode):
            d.unlink(missing_ok=True)
            old += 1
    return old


@app.periodic(cron="23 * * * *")
@app.task(name="budget.reconcile", queue=Q_MAINT, queueing_lock="budget.reconcile")
async def budget_reconcile(timestamp: int) -> None:
    """Every hour: read fal's and our RunPod endpoints' bills (free) and book what the estimates missed."""
    from studio.budget.reconcile import by_route, reconcile

    async with session_scope() as s:
        results = await reconcile(s, days=3)
        # what the bills say of each route's estimates, logged when this hour booked something new
        routes = await by_route(s, datetime.now(UTC) - timedelta(days=7)) if any(r.booked_usd for r in results) else []
    for r in results:
        if r.booked_usd or r.status not in ("ok", "skipped"):
            log.info("reconcile %s: %s, %d checked, booked %+.4f%s", r.provider, r.status, r.checked, r.booked_usd,
                     f" ({r.detail})" if r.detail else "")
    if routes:
        log.info("reconcile bill/estimate by route, 7 days: %s", "; ".join(
            f"{b.route_id} {b.ratio:.2f} ({b.count} takes)" if b.ratio is not None else f"{b.route_id} unestimated"
            for b in routes))
