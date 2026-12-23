"""The queue's tables come from procrastinate: a new database gets the installed version's whole schema, an existing one
the SQL files that version ships, through our migrations."""

from __future__ import annotations

import asyncio
import uuid
from pathlib import Path

from procrastinate.schema import SchemaManager
from sqlalchemy import text

from studio.db.session import get_engine, session_scope

SERVER_DIR = Path(__file__).resolve().parents[2]


def test_our_migrations_cover_every_sql_file_procrastinate_ships():
    # the other tests run on new databases, so only this one notices a newer version's files an existing one would miss
    newest = max(p.stem for p in Path(SchemaManager.get_migrations_path()).glob("*.sql"))
    assert newest == "03.12.00_51_post_drop_id_lock_index", f"add a migration that runs the files up to {newest}"


async def test_a_job_queued_before_the_upgrade_runs_after_it(db):
    from alembic import command
    from alembic.config import Config

    cfg = Config(str(SERVER_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(SERVER_DIR / "migrations"))
    queue = f"test-{uuid.uuid4().hex}"
    await get_engine().dispose()  # no pooled connection may hold a lock the migration waits for
    await asyncio.to_thread(command.downgrade, cfg, "1b2c3d4e5f6a")
    try:
        async with session_scope() as s:  # as procrastinate 3.10 defers one
            await s.execute(
                text(
                    "SELECT procrastinate_defer_jobs_v1(ARRAY[ROW(:q, 'maint.reap', 0, 'l', NULL, '{}', NULL)]"
                    "::procrastinate_job_to_defer_v1[])"
                ),
                {"q": queue},
            )
    finally:
        await get_engine().dispose()
        await asyncio.to_thread(command.upgrade, cfg, "head")
    async with session_scope() as s:
        worker = await s.scalar(text("SELECT worker_id FROM procrastinate_register_worker_v1()"))
        job = (
            await s.execute(
                text("SELECT task_name, lock_mode::text FROM procrastinate_fetch_job_v2(ARRAY[:q]::varchar[], :w)"),
                {"q": queue, "w": worker},
            )
        ).one()
    assert tuple(job) == ("maint.reap", "ordered")
