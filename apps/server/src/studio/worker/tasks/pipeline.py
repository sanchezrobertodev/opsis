"""Pipeline jobs: `pipeline.advance` (reconcile a run) and `pipeline.step` (run one local step)."""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timedelta

from procrastinate.exceptions import AlreadyEnqueued
from sqlalchemy import select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from studio import phone
from studio.db.models import PipelineRun, PipelineStep, RunStatus, StepStatus, User
from studio.db.session import session_scope
from studio.pipelines.engine import Effects, execute_step, reconcile
from studio.pipelines.recipes import get_recipe
from studio.worker.app import Q_CPU, Q_MAINT, app
from studio.worker.tasks.assets import defer_derive
from studio.worker.tasks.generation import defer_cancel_remote, defer_submit

log = logging.getLogger(__name__)
RUN_BUSY_RETRY_S = 5


async def defer_advance(run_id: uuid.UUID, delay_s: float | None = None) -> None:
    try:
        # no procrastinate `lock`: advance() takes the run row instead, and a lock held by the job of a killed
        # worker (left `doing` forever) kept every later advance of the run waiting
        await pipeline_advance.configure(queueing_lock=f"advance:{run_id}",
                                         schedule_in={"seconds": delay_s} if delay_s else None,
                                         ).defer_async(run_id=str(run_id))
    except AlreadyEnqueued:
        pass  # one queued advance per run is enough; it reads the latest state when it runs


async def defer_step(step_id: uuid.UUID) -> None:
    try:
        await pipeline_step.configure(queueing_lock=f"step:{step_id}").defer_async(step_id=str(step_id))
    except AlreadyEnqueued:
        pass


async def apply(fx: Effects, run_id: uuid.UUID) -> None:
    """Hand post-commit work to the queue."""
    for gen_id in fx.submit:
        await defer_submit(gen_id)
    for step_id in fx.steps:
        await defer_step(step_id)
    for attempt_id in fx.cancel_remote:
        await defer_cancel_remote(attempt_id)
    for asset_id in fx.derive:
        await defer_derive(asset_id)
    if fx.advance:
        await defer_advance(run_id)


@app.task(name="pipeline.advance", queue=Q_MAINT, retry=3)
async def pipeline_advance(run_id: str) -> None:
    await advance(uuid.UUID(run_id))


class _RunBusy(Exception):
    pass


async def advance(run_id: uuid.UUID) -> None:
    fx = Effects()
    try:
        async with session_scope() as s:
            try:
                run = await s.get(PipelineRun, run_id, with_for_update={"nowait": True})
            except DBAPIError as exc:
                if _lock_not_available(exc):
                    raise _RunBusy from exc
                raise
            if run is None:
                return
            was, since = run.status, run.updated_at
            await reconcile(s, run, fx)
            tell_in = await _tell_in(s, run, was, since) if run.status != was else None
            at = run.updated_at.isoformat() if tell_in is not None else ""
    except _RunBusy:
        # held by a request (a cancel waiting for a step) or another advance: come back soon rather than sit in a
        # worker slot waiting for it, which every advance of the run would do
        await defer_advance(run_id, RUN_BUSY_RETRY_S)
        return
    except DBAPIError as exc:
        if _lock_not_available(exc):
            return  # one of its steps is running; that step advances the run when it finishes
        raise
    await apply(fx, run_id)
    if tell_in is not None:
        await pipeline_message.configure(schedule_in={"seconds": tell_in}).defer_async(run_id=str(run_id), at=at)


async def _tell_in(s: AsyncSession, run: PipelineRun, was: RunStatus, since: datetime) -> float | None:
    """How many seconds from now to tell the user about a run that just stopped (None: not at all): once they've been
    away from it for a while. `since`: the row's last change, which for a running one is when they last started,
    answered or changed it. A run that's done while they're still there needs no message."""
    if run.status not in phone.TITLES or not phone.address(await s.get_one(User, run.user_id)):
        return None
    await s.flush()
    await s.refresh(run, ["updated_at"])  # now, by the database's clock like `since`
    if was == RunStatus.waiting:  # it stopped straight after their answer
        since = run.updated_at
    left = since + phone.AWAY - run.updated_at
    if left > timedelta(0) and run.status == RunStatus.succeeded:
        return None
    return max(0.0, left.total_seconds())


@app.task(name="pipeline.message", queue=Q_MAINT, retry=2)
async def pipeline_message(run_id: str, at: str) -> None:
    """Tell the user on their phone where a run has got to, unless it has gone on since `at` (they answered)."""
    async with session_scope() as s:
        run = await s.get(PipelineRun, uuid.UUID(run_id))
        if run is None or run.updated_at.isoformat() != at:
            return
        url = phone.address(await s.get_one(User, run.user_id))
        asked = (await s.execute(select(PipelineStep).where(
            PipelineStep.run_id == run.id, PipelineStep.status == StepStatus.waiting))).scalars().all()
    recipe = get_recipe(run.recipe)
    text = recipe.name if recipe else "A run"
    if asked:  # of two, the one the most hangs on, as on its page
        text += f": {max(asked, key=lambda st: len(st.depends_on)).label}"
    if url:
        await phone.send(url, phone.TITLES[run.status], text, f"/runs/{run.id}")


def _lock_not_available(exc: DBAPIError) -> bool:
    code = getattr(exc.orig, "sqlstate", None) or getattr(exc.orig, "pgcode", None)
    return code == "55P03" or "LockNotAvailable" in repr(exc.orig)


@app.task(name="pipeline.step", queue=Q_CPU, retry=0)
async def pipeline_step(step_id: str) -> None:
    await run_step(uuid.UUID(step_id))


async def run_step(step_id: uuid.UUID) -> None:
    async with session_scope() as s:
        step = await s.get(PipelineStep, step_id, with_for_update=True)
        if step is None or step.status != StepStatus.running:
            return
        run = await s.get(PipelineRun, step.run_id)
        assert run is not None
        derive = await execute_step(s, step, run)
        run_id = run.id
    for asset_id in derive:
        await defer_derive(asset_id)
    await defer_advance(run_id)
