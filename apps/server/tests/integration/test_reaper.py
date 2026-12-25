"""The reaper and the queue recover from a worker that died mid-job, and old provider leftovers are swept."""

from __future__ import annotations

import os
import time
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import text

from studio.db.session import session_scope
from studio.providers.common import results_root
from studio.storage.local import get_storage
from studio.worker.app import app
from studio.worker.tasks.maintenance import reap, stop_restored_work
from studio.worker.tasks.pipeline import defer_advance


async def test_an_advance_left_doing_by_a_killed_worker_does_not_hold_up_its_run(in_memory_queue):
    run_id = uuid.uuid4()
    await defer_advance(run_id)
    (stuck,) = in_memory_queue.jobs.values()
    stuck["status"] = "doing"  # fetched, then the worker was killed: it stays `doing` forever
    await defer_advance(run_id)  # the reaper wakes the run again
    worker_id = await app.job_manager.register_worker()
    job = await app.job_manager.fetch_job(queues=None, worker_id=worker_id)
    assert job is not None and job.task_name == "pipeline.advance" and job.id != stuck["id"]


async def test_an_advance_never_waits_for_its_run_in_a_worker_slot(db, in_memory_queue):
    """A run held for minutes (a cancel waiting for an ffmpeg step) would otherwise fill every slot with its advances."""
    from studio.config import get_settings
    from studio.db.models import PipelineRun
    from studio.worker.tasks.pipeline import advance

    async with session_scope() as s:
        run = PipelineRun(user_id=get_settings().owner_user_id, recipe="sequence", title="held", input={})
        s.add(run)
    async with session_scope() as s:
        await s.get(PipelineRun, run.id, with_for_update=True)  # held while the advance runs
        start = time.monotonic()
        await advance(run.id)
        assert time.monotonic() - start < 5
    (later,) = in_memory_queue.jobs.values()
    assert later["task_name"] == "pipeline.advance" and later["args"] == {"run_id": str(run.id)}
    assert later["scheduled_at"] is not None  # comes back shortly


async def test_reap_frees_an_advance_queued_with_the_old_run_lock_behind_a_killed_worker(db, in_memory_queue):
    queue, run_id = f"test-{uuid.uuid4().hex}", uuid.uuid4()
    async with session_scope() as s:  # deferred by the old code: the killed worker's job, then the reaper's
        await s.execute(
            text(
                "INSERT INTO procrastinate_jobs (queue_name, task_name, lock, queueing_lock, status) VALUES "
                "(:q, 'pipeline.advance', :lock, NULL, 'doing'), (:q, 'pipeline.advance', :lock, :ql, 'todo')"
            ),
            {"q": queue, "lock": f"run:{run_id}", "ql": f"advance:{run_id}"},
        )
        behind = (
            await s.execute(
                text("SELECT id FROM procrastinate_jobs WHERE queue_name = :q AND status = 'todo'"),
                {"q": queue},
            )
        ).scalar_one()

    await reap(datetime.now(UTC))
    async with session_scope() as s:
        worker = (
            await s.execute(text("SELECT worker_id FROM procrastinate_register_worker_v1()"))
        ).scalar_one()
        fetched = (
            await s.execute(
                text("SELECT id FROM procrastinate_fetch_job_v2(ARRAY[:q]::varchar[], :w)"),
                {"q": queue, "w": worker},
            )
        ).scalar_one()
    assert fetched == behind


async def test_parked_provider_results_are_swept_after_two_days(db, in_memory_queue):
    old, fresh = (results_root() / provider / uuid.uuid4().hex for provider in ("google", "elevenlabs"))
    for d in (old, fresh):
        d.mkdir(parents=True)
        (d / "out.png").write_bytes(b"png")
    three_days_ago = time.time() - 3 * 86400
    os.utime(old, (three_days_ago, three_days_ago))

    counts = await reap(datetime.now(UTC))
    assert counts["parked_results"] == 1
    assert not old.exists() and (fresh / "out.png").exists()


async def test_leftover_temp_files_are_swept_after_a_day(db, in_memory_queue):
    tmp = get_storage().temp_dir()
    old_file, old_dir, fresh = tmp / f"upload-{uuid.uuid4().hex}.mp4", tmp / f"cut-{uuid.uuid4().hex}", tmp / f"join-{uuid.uuid4().hex}"
    old_file.write_bytes(b"mp4")
    old_dir.mkdir()
    (old_dir / "part.wav").write_bytes(b"wav")
    fresh.write_bytes(b"in use")
    rendering = tmp / "renders" / uuid.uuid4().hex  # a render still taking frames, in a folder that looks old
    rendering.mkdir(parents=True)
    two_days_ago = time.time() - 2 * 86400
    for p in (old_file, old_dir, tmp / "renders"):
        os.utime(p, (two_days_ago, two_days_ago))

    counts = await reap(datetime.now(UTC))
    assert counts["temp"] >= 2  # others' leftovers in the shared test folder may go too
    assert not old_file.exists() and not old_dir.exists() and fresh.exists() and rendering.exists()
    fresh.unlink()
    rendering.rmdir()


async def test_a_restored_database_doesnt_pay_again_for_what_it_had_under_way(db, in_memory_queue):
    """A dump holds the takes that waited and the runs that were going then; most have been made and paid for since."""
    from studio.config import get_settings
    from studio.db.models import (
        Asset,
        Generation,
        PipelineRun,
        PipelineStep,
        Post,
        PostStatus,
        RunStatus,
        StepKind,
        StepStatus,
    )
    from studio.domain.enums import AssetKind, AssetSource, AssetStatus, GenStatus
    from studio.ops.backups import RESTORED

    owner = get_settings().owner_user_id
    async with session_scope() as s:
        going, asking, retried = (PipelineRun(user_id=owner, recipe="sequence", title=t, input={}, status=st)
                                  for t, st in (("going", RunStatus.running), ("asking", RunStatus.waiting),
                                                ("retried", RunStatus.running)))
        queued, sent = (Generation(user_id=owner, model_id="kling-4.0", mode="t2v", output_type="video", status=st,
                                   request={"prompt": "x"}) for st in (GenStatus.queued, GenStatus.in_progress))
        s.add_all([going, asking, retried, queued, sent])
        await s.flush()
        restored = datetime.now(UTC)
        retried.updated_at = restored + timedelta(seconds=5)
        later = Generation(user_id=owner, model_id="kling-4.0", mode="t2v", output_type="video", request={"prompt": "x"},
                           status=GenStatus.queued, created_at=restored + timedelta(seconds=5))
        s.add(later)
        writing, take = (PipelineStep(run_id=going.id, key=k, kind=k2, label=k, status=StepStatus.running, input={},
                                      input_hash="x", generation_id=g)
                         for k, k2, g in (("script", StepKind.llm, None), ("shot", StepKind.generate, sent.id)))
        film = Asset(user_id=owner, kind=AssetKind.video, status=AssetStatus.ready, source=AssetSource.upload,
                     mime="video/mp4", storage_key="x")
        s.add_all([writing, take, film])
        await s.flush()
        post = Post(user_id=owner, asset_id=film.id, mock=False, title="x", description="", tags=[], privacy="private",
                    made_for_kids=False, synthetic=True, size=9, sent=4, tries=0, session_url="https://upload.example/1")
        s.add(post)
        name = (await s.execute(text("SELECT current_database()"))).scalar_one()

    async def now() -> list:
        async with session_scope() as s:
            return [(await s.get(type(row), row.id)).status for row in (going, asking, retried, queued, sent, writing, take, later,
                                                                          post)]

    before = await now()
    await stop_restored_work()  # an ordinary start leaves everything be
    assert await now() == before
    async with session_scope() as s:
        await s.execute(text(f'COMMENT ON DATABASE "{name}" IS \'{RESTORED}{restored.isoformat()}\''))
    await stop_restored_work()
    after = [RunStatus.failed, RunStatus.waiting, RunStatus.running, GenStatus.canceled, GenStatus.in_progress, StepStatus.canceled,
             StepStatus.running, GenStatus.queued, PostStatus.unknown]
    # a take already at its provider is still followed to its result; one asked for since the restore isn't touched
    assert await now() == after
    async with session_scope() as s:
        assert "restored from a backup" in (await s.get(PipelineRun, going.id)).error
        assert (await s.execute(text("SELECT shobj_description(oid, 'pg_database') FROM pg_database "
                                     "WHERE datname = current_database()"))).scalar_one() is None  # once only
        (await s.get(Generation, later.id)).status = GenStatus.canceled  # nothing a later test's reaper would send
        await s.delete(await s.get(Post, post.id))
