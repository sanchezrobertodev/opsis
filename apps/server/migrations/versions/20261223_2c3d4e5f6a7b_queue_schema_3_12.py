"""queue schema for procrastinate 3.12

Runs the SQL migrations procrastinate ships for 3.11 and 3.12: a lock mode per job, new functions to defer jobs (the
old ones go, so code still on 3.10 can't defer any more) and an index that finds a lock's other jobs. A new database
has all of it already, since b1a2c3d4e5f6 applies the installed version's whole schema.

Revision ID: 2c3d4e5f6a7b
Revises: 1b2c3d4e5f6a
Create Date: 2026-12-23 09:00:00

"""

from collections.abc import Sequence
from pathlib import Path

import sqlalchemy as sa
from alembic import op
from procrastinate.schema import SchemaManager
from sqlalchemy.util import await_

revision: str = "2c3d4e5f6a7b"
down_revision: str | Sequence[str] | None = "1b2c3d4e5f6a"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UPGRADES = (
    "03.11.00_01_pre_fetch_job_skip_null_lock",
    "03.12.00_01_pre_add_lock_mode",
    "03.12.00_02_pre_retry_job_fail_on_queueing_lock_conflict",
    "03.12.00_03_pre_add_todo_doing_lock_index",
    "03.12.00_50_post_add_lock_mode",
    "03.12.00_51_post_drop_id_lock_index",
)


def _upstream(name: str) -> str:
    return (Path(SchemaManager.get_migrations_path()) / f"{name}.sql").read_text(encoding="utf-8")


def _run(sql: str) -> None:
    # the raw connection, as in b1a2c3d4e5f6: asyncpg can't prepare several statements at once
    raw = op.get_bind().connection.dbapi_connection
    await_(raw.driver_connection.execute(sql))


def upgrade() -> None:
    if op.get_bind().scalar(sa.text("SELECT to_regtype('procrastinate_lock_mode') IS NOT NULL")):
        return
    for name in UPGRADES:
        # upstream makes and drops its indexes CONCURRENTLY, which can't run in a transaction. The queue is small, and in
        # one transaction an upgrade that fails leaves nothing half done.
        _run(_upstream(name).replace(" CONCURRENTLY", ""))


def downgrade() -> None:
    """Back to 3.10's schema. procrastinate ships no way down, but it still ships the files that made these functions."""
    _run("""
        DROP FUNCTION procrastinate_defer_periodic_job_v3;
        DROP FUNCTION procrastinate_defer_jobs_v2;
        DROP FUNCTION procrastinate_retry_job_v2;
        DROP TYPE procrastinate_job_to_defer_v2;
        ALTER TABLE procrastinate_jobs DROP COLUMN lock_mode;
        DROP TYPE procrastinate_lock_mode;
        DROP INDEX procrastinate_jobs_todo_doing_lock_idx_v1;
        CREATE INDEX procrastinate_jobs_id_lock_idx_v1 ON procrastinate_jobs (id, lock)
            WHERE status = ANY (ARRAY['todo'::procrastinate_job_status, 'doing'::procrastinate_job_status]);
    """)
    _run(_upstream("03.02.00_01_pre_batch_defer_jobs"))
    _run(_upstream("03.03.00_01_pre_priority_lock_fetch_job"))
    retry = _upstream("03.04.00_01_pre_add_retry_failed_job_procedure")
    _run(retry[retry.index("CREATE FUNCTION") :])  # what comes before it adds an event type, which is still there
