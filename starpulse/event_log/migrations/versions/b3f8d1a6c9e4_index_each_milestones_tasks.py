"""Index each milestone's tasks by state and archive time, so a milestone's task counts read no task row.

The index is derived, so the release before this one runs with it present and a rollback drops it.

Revision ID: b3f8d1a6c9e4
Revises: 9e4c1a7b3f5d
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b3f8d1a6c9e4"
down_revision: str | tuple[str, ...] | None = "9e4c1a7b3f5d"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index(
        "ix_tasks_milestone",
        "tasks",
        ["milestone_id", "state_id", "archived_on"],
        sqlite_where=sa.text("milestone_id IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("ix_tasks_milestone", table_name="tasks")
