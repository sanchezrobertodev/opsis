"""a posted video's viewers

Revision ID: 4e5f6a7b8c9d
Revises: 3d4e5f6a7b8c
Create Date: 2026-12-25 09:00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "4e5f6a7b8c9d"
down_revision: str | Sequence[str] | None = "3d4e5f6a7b8c"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("posts", sa.Column("viewers", postgresql.JSONB(astext_type=sa.Text(), none_as_null=True), nullable=True))
    op.add_column("posts", sa.Column("viewers_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("posts", sa.Column("viewers_note", sa.Text(), nullable=True))


def downgrade() -> None:
    for column in ("viewers_note", "viewers_at", "viewers"):
        op.drop_column("posts", column)
