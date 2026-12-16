"""Drop `jobs`: nothing writes or reads it, and the release before this one classes it dead.

The pushed workflows it held are in the Run History (`run_history`, `runs`, `workflows`). A rollback runs `downgrade`,
which creates the table empty.

Revision ID: b4d9e1a7c3f5
Revises: b8e3d5a1c7f2
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b4d9e1a7c3f5"
down_revision: str | tuple[str, ...] | None = "b8e3d5a1c7f2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None
renames_or_drops = True

_RUN_STATUSES = "'not_started', 'queued', 'running', 'succeeded', 'failed', 'aborted', 'skipped'"


def upgrade() -> None:
    op.drop_table("jobs")


def downgrade() -> None:
    op.create_table(
        "jobs",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("instance", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("run_id", sa.String(), nullable=False),
        sa.Column("started_at", sa.String(), nullable=False),
        sa.Column("finished_at", sa.String(), nullable=False),
        sa.Column("steps", sa.JSON(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("instance", "name"),
        sa.CheckConstraint(f"status IN ({_RUN_STATUSES})", name="ck_jobs_status"),
    )
