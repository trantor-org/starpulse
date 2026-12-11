"""Drop the scheduler_runs table.

The release before this one neither reads nor writes it, and classes it dead: a run is a `/metrics` observation and
admission prices a task by its prior.

Revision ID: a7d2c4e6f018
Revises: c8e1a4d7f302
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a7d2c4e6f018"
down_revision: str | tuple[str, ...] | None = "c8e1a4d7f302"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_table("scheduler_runs", if_exists=True)


def downgrade() -> None:
    """The table comes back empty: nothing read the rows it held."""
    op.create_table(
        "scheduler_runs",
        sa.Column("id", sa.String, primary_key=True),
        sa.Column("seq", sa.Integer, nullable=False, unique=True),
        sa.Column("tier", sa.String, nullable=False),
        sa.Column("points", sa.Integer, nullable=False),
        sa.Column("outcome", sa.String, nullable=False),
        sa.Column("duration_s", sa.Float, nullable=False),
        sa.Column("peak", sa.JSON, nullable=False),
        sa.Column("recorded_at", sa.Float, nullable=False),
        sa.Column("task_id", sa.String, nullable=False),
        sa.ForeignKeyConstraint(
            ["task_id"],
            ["tasks.uuid"],
            name="fk_scheduler_runs_task_id_tasks",
            ondelete="CASCADE",
            deferrable=True,
            initially="DEFERRED",
        ),
    )
    op.create_index("ix_scheduler_runs_tier_points", "scheduler_runs", ["tier", "points"])
    op.create_index("ix_scheduler_runs_task_id", "scheduler_runs", ["task_id"])
