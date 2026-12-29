"""Copy every row of `action_runs` into `actor_history`, the table of what the task actor did, with its id and key.

The release before reads and writes `action_runs` alone, so an action it opened after the copy would never be closed, and
one it closed would be taken again. The move is marked for that: a switch holds the old workers while it runs, and a
rollback runs `downgrade`, which writes the actions as they stand back where that release reads them. The old table
stays, read and written by nothing.

Revision ID: e4b7d2f9a6c3
Revises: c8f3a6d1b9e4
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "e4b7d2f9a6c3"
down_revision: str | tuple[str, ...] | None = "c8f3a6d1b9e4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None
renames_or_drops = True

_COLUMNS = "id, key, task_id, policy, policy_version, rule, kind, outcome, reason, depth, started_on, ended_on"


def upgrade() -> None:
    task = sa.ForeignKey("tasks.id", ondelete="CASCADE", deferrable=True, initially="DEFERRED")
    op.create_table(
        "actor_history",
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
        sa.CheckConstraint("outcome IN ('waiting', 'done', 'failed')", name="ck_actor_history_outcome"),
    )
    op.execute(f"INSERT INTO actor_history ({_COLUMNS}) SELECT {_COLUMNS} FROM action_runs")
    op.create_index("ix_actor_history_task", "actor_history", ["task_id"])
    waiting = sa.text("outcome = 'waiting'")
    op.create_index("ix_actor_history_waiting", "actor_history", ["task_id"], sqlite_where=waiting)


def downgrade() -> None:
    op.execute("DELETE FROM action_runs")
    op.execute(f"INSERT INTO action_runs ({_COLUMNS}) SELECT {_COLUMNS} FROM actor_history")
    op.drop_table("actor_history")
