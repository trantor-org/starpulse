"""Drop `worker_state`: nothing writes or reads it, and the release before this one classes it dead.

A rollback runs `downgrade`, which creates the table empty.

Revision ID: e4b8c2d6a1f9
Revises: c3e8a1f5b9d2
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "e4b8c2d6a1f9"
down_revision: str | tuple[str, ...] | None = "c3e8a1f5b9d2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None
renames_or_drops = True


def upgrade() -> None:
    op.drop_table("worker_state")


def downgrade() -> None:
    op.create_table(
        "worker_state",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("name", sa.String(), nullable=False, unique=True),
        sa.Column("state", sa.JSON(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
