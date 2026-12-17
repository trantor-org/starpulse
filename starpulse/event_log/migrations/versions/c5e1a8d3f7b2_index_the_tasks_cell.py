"""Index each task's key with its kind, size and labels, so the spend read of a cell's peers reads no task row.

The index is derived, so the release before this one runs with it present and a rollback drops it.

Revision ID: c5e1a8d3f7b2
Revises: b4d9e1a7c3f5
"""

from collections.abc import Sequence

from alembic import op

revision: str = "c5e1a8d3f7b2"
down_revision: str | tuple[str, ...] | None = "b4d9e1a7c3f5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index("ix_tasks_cell", "tasks", ["key", "kind", "size", "labels"])


def downgrade() -> None:
    op.drop_index("ix_tasks_cell", table_name="tasks")
