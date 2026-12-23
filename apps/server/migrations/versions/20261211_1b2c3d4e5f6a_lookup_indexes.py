"""lookup indexes

Indexes for lookups that scanned whole tables as history grew: a run's takes (`generations.group_id`), a run's Claude
charges (`spend_ledger.pipeline_run_id`) and the reaper's pruning of old events (`job_events.created_at`).

Revision ID: 1b2c3d4e5f6a
Revises: 01a2b3c4d5e6
Create Date: 2026-12-11 09:00:00

"""

from collections.abc import Sequence

from alembic import op

revision: str = "1b2c3d4e5f6a"
down_revision: str | Sequence[str] | None = "01a2b3c4d5e6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

INDEXES = (("generations", "group_id"), ("spend_ledger", "pipeline_run_id"), ("job_events", "created_at"))


def upgrade() -> None:
    for table, column in INDEXES:
        op.create_index(op.f(f"ix_{table}_{column}"), table, [column], unique=False)


def downgrade() -> None:
    for table, column in INDEXES:
        op.drop_index(op.f(f"ix_{table}_{column}"), table_name=table)
