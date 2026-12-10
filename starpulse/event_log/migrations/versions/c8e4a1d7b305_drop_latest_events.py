"""Drop the latest_events table.

The release before this one neither reads nor writes it, and classes it dead: `f4b8d2a60c19` took its dispatch facts onto
`session_tasks`.

Revision ID: c8e4a1d7b305
Revises: f4b8d2a60c19
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c8e4a1d7b305"
down_revision: str | tuple[str, ...] | None = "f4b8d2a60c19"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_table("latest_events", if_exists=True)


def downgrade() -> None:
    """The table comes back empty: nothing read the rows it held."""
    op.create_table(
        "latest_events",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("event_id", sa.String, nullable=False, unique=True),
        sa.Column("run", sa.String),
        sa.Column("machine", sa.String, nullable=False),
        sa.Column("event", sa.String, nullable=False),
        sa.Column("actor", sa.String),
        sa.Column("occurred_at", sa.Float, nullable=False),
        sa.Column("sha", sa.String),
        sa.Column("task_uuid", sa.String),
        sa.Column("state", sa.String),
        sa.Column("machine_version", sa.String),
        sa.Column("fields", sa.JSON, nullable=True),
        if_not_exists=True,
    )
    op.create_index(
        "ix_latest_events_task_uuid", "latest_events", ["task_uuid", "machine", "event"], if_not_exists=True
    )
    op.create_index("ix_latest_events_run", "latest_events", ["run", "machine", "event"], if_not_exists=True)
