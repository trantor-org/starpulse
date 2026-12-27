"""Index each task's completion time by its id, so the list of settled spend counts and orders tasks without their rows.

The index is derived, so the release before this one runs with it present and a rollback drops it.

Revision ID: d8b2f4a6c1e9
Revises: c7a1e5f9b3d2
"""

from collections.abc import Sequence

from alembic import op

revision: str = "d8b2f4a6c1e9"
down_revision: str | tuple[str, ...] | None = "c7a1e5f9b3d2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index("ix_tasks_completion", "tasks", ["id", "completed_on"])


def downgrade() -> None:
    op.drop_index("ix_tasks_completion", table_name="tasks")
