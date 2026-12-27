"""Keep the figures each task finished with in `settled_spend`. A downgrade leaves the table.

Revision ID: c7a1e5f9b3d2
Revises: b4f9c2d7a1e3
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c7a1e5f9b3d2"
down_revision: str | tuple[str, ...] | None = "b4f9c2d7a1e3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    task = sa.ForeignKey("tasks.id", ondelete="CASCADE", deferrable=True, initially="DEFERRED")
    op.create_table(
        "settled_spend",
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
        if_not_exists=True,  # a downgrade leaves the table
    )


def downgrade() -> None:
    """Leave the table: the release before ignores it."""
