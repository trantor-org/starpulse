"""Index the tasks that list a dependency, so restating a touched task's dependents reads the index, not the task table.

Without it each fold batch scanned every task row, reading its description, plan and notes to reach `dependencies`.
The release before this one ignores the index.

Revision ID: 0091
Revises: 0090
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0091"
down_revision: str | tuple[str, ...] | None = "0090"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index(
        "ix_starpulse_tasks_dependents",
        "starpulse_tasks",
        ["id", "dependencies"],
        sqlite_where=sa.text("dependencies != '[]'"),
        if_not_exists=True,
    )


def downgrade() -> None:
    op.drop_index("ix_starpulse_tasks_dependents", "starpulse_tasks")
