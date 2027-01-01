"""Drop `settled_spend`, the figures `GET /api/v1/taskSpend` listed: that route is gone.

A rollback runs `downgrade`, which creates the table again, empty: no event rebuilds the figures.

Revision ID: b8d4f1a6c3e9
Revises: a7c3e9b1d5f4
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b8d4f1a6c3e9"
down_revision: str | tuple[str, ...] | None = "a7c3e9b1d5f4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None
renames_or_drops = True
TABLE = "settled_spend"


def upgrade() -> None:
    op.drop_table(TABLE)


def downgrade() -> None:
    task = sa.ForeignKey("tasks.id", ondelete="CASCADE", deferrable=True, initially="DEFERRED")
    op.create_table(
        TABLE,
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("task_id", sa.String(), task, nullable=False),
        sa.Column("settled_on", sa.DateTime(), nullable=False),
        sa.Column("profile", sa.String(), nullable=False),
        sa.Column("ratio", sa.Float(), nullable=False),
        sa.Column("wte", sa.Float(), nullable=False),
        sa.Column("steps", sa.Integer(), nullable=False),
        sa.Column("steps_ratio", sa.Float()),
        sa.Column("wps_ratio", sa.Float()),
        sa.UniqueConstraint("task_id"),
    )
