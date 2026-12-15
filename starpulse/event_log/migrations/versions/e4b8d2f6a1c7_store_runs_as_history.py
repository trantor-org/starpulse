"""Add the Run History and the Run read model folded from it: `run_history`, `runs` and `workflows`.

Nothing reads or writes them in the release before this one, which keeps the `jobs` table the pushed workflows were
saved in. A rollback leaves the new tables as they are.

Revision ID: e4b8d2f6a1c7
Revises: e4b8c2d6a1f9
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "e4b8d2f6a1c7"
down_revision: str | tuple[str, ...] | None = "e4b8c2d6a1f9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_RUN_STATUSES = "'not_started', 'queued', 'running', 'succeeded', 'failed', 'aborted', 'skipped'"


def upgrade() -> None:
    op.create_table(
        "run_history",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("event_id", sa.String(), nullable=False),
        sa.Column("event", sa.String(), nullable=False),
        sa.Column("instance", sa.String(), nullable=False),
        sa.Column("workflow", sa.String(), nullable=False),
        sa.Column("run_id", sa.String(), nullable=True),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("seq"),
        sa.UniqueConstraint("event_id"),
    )
    op.create_table(
        "runs",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("instance", sa.String(), nullable=False),
        sa.Column("workflow", sa.String(), nullable=False),
        sa.Column("run_id", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("task", sa.String(), nullable=True),
        sa.Column("pr", sa.Integer(), nullable=True),
        sa.Column("commit_sha", sa.String(), nullable=True),
        sa.Column("attempt", sa.Integer(), nullable=True),
        sa.Column("failure", sa.String(), nullable=True),
        sa.Column("url", sa.String(), nullable=True),
        sa.Column("steps", sa.JSON(), nullable=False),
        sa.CheckConstraint(f"status IN ({_RUN_STATUSES})", name="ck_runs_status"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("instance", "workflow", "run_id"),
    )
    op.create_table(
        "workflows",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("instance", sa.String(), nullable=False),
        sa.Column("workflow", sa.String(), nullable=False),
        sa.Column("schedule", sa.JSON(), nullable=False),
        sa.Column("pool", sa.String(), nullable=False),
        sa.Column("rerun", sa.JSON(), nullable=True),
        sa.Column("start_url", sa.String(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("instance", "workflow"),
    )


def downgrade() -> None:
    """Leave the tables: the release before ignores them, and dropping one needs the release that stopped using it."""
