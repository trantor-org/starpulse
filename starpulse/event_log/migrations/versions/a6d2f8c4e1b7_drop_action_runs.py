"""Drop `action_runs`: `actor_history` replaced it, and the release before this one classes it dead.

A rollback runs `downgrade`, which creates the table again and fills it from `actor_history`.

Revision ID: a6d2f8c4e1b7
Revises: e4b7d2f9a6c3
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a6d2f8c4e1b7"
down_revision: str | tuple[str, ...] | None = "e4b7d2f9a6c3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None
renames_or_drops = True

_COLUMNS = "id, key, task_id, policy, policy_version, rule, kind, outcome, reason, depth, started_on, ended_on"


def upgrade() -> None:
    op.drop_table("action_runs")


def downgrade() -> None:
    task = sa.ForeignKey("tasks.id", ondelete="CASCADE", deferrable=True, initially="DEFERRED")
    op.create_table(
        "action_runs",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("key", sa.String(), nullable=False, unique=True),
        sa.Column("task_id", sa.String(), task, nullable=True),
        sa.Column("policy", sa.String()),
        sa.Column("policy_version", sa.Integer()),
        sa.Column("rule", sa.String()),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("outcome", sa.String(), nullable=False),
        sa.Column("reason", sa.String()),
        sa.Column("depth", sa.Integer(), nullable=False),
        sa.Column("started_on", sa.DateTime(), nullable=False),
        sa.Column("ended_on", sa.DateTime()),
        sa.CheckConstraint("outcome IN ('waiting', 'done', 'failed')", name="ck_action_runs_outcome"),
    )
    op.execute(f"INSERT INTO action_runs ({_COLUMNS}) SELECT {_COLUMNS} FROM actor_history")
    op.create_index("ix_action_runs_task", "action_runs", ["task_id"])
    waiting = sa.text("outcome = 'waiting'")
    op.create_index("ix_action_runs_waiting", "action_runs", ["task_id"], sqlite_where=waiting)
