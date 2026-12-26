"""Keep a row for each run of a policy action, in `action_runs`. A downgrade leaves the table.

Revision ID: d7c2a5f9e3b1
Revises: c6f1b8d4a2e7
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d7c2a5f9e3b1"
down_revision: str | tuple[str, ...] | None = "c6f1b8d4a2e7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    task = sa.ForeignKey("tasks.id", ondelete="CASCADE", deferrable=True, initially="DEFERRED")
    op.create_table(
        "action_runs",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("key", sa.String(), nullable=False, unique=True),
        sa.Column("task_id", sa.String(), task, nullable=True),
        sa.Column("policy", sa.String(), nullable=False),
        sa.Column("policy_version", sa.Integer(), nullable=False),
        sa.Column("rule", sa.String(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("outcome", sa.String(), nullable=False),
        sa.Column("reason", sa.String()),
        sa.Column("depth", sa.Integer(), nullable=False),
        sa.Column("started_on", sa.DateTime(), nullable=False),
        sa.Column("ended_on", sa.DateTime()),
        sa.CheckConstraint("outcome IN ('waiting', 'done', 'failed')", name="ck_action_runs_outcome"),
        if_not_exists=True,  # a downgrade leaves the table
    )
    op.create_index("ix_action_runs_task", "action_runs", ["task_id"], if_not_exists=True)
    waiting = sa.text("outcome = 'waiting'")
    op.create_index("ix_action_runs_waiting", "action_runs", ["task_id"], sqlite_where=waiting, if_not_exists=True)


def downgrade() -> None:
    """Leave the table: the release before ignores it."""
