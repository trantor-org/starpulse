"""Drop `tasks.members` and its partial index: nothing creates a batch umbrella, so nothing reads a task's batch members.

The release before this one still declares the column, so the drop is marked: a rollback runs `downgrade`, which adds
it back empty. The event log keeps every `members` an Event recorded, which the fold now skips.

Revision ID: f2c7a9d4e1b8
Revises: a7c3e9b5d1f4
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "f2c7a9d4e1b8"
down_revision: str | tuple[str, ...] | None = "a7c3e9b5d1f4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None
renames_or_drops = True


def upgrade() -> None:
    op.drop_index("ix_tasks_members", table_name="tasks")
    op.drop_column("tasks", "members")


def downgrade() -> None:
    op.add_column("tasks", sa.Column("members", sa.JSON(), nullable=False, server_default="{}"))
    op.create_index("ix_tasks_members", "tasks", ["key", "members"], sqlite_where=sa.text("members != '{}'"))
