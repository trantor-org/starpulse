"""Each unarchived task that stores the regression tier carries the `regression` label, which decides it from now on.

A task that has the label keeps its labels as they are. A downgrade takes none off: which it had before is not stored.

Revision ID: c6e1a8d3f5b2
Revises: b5d2e8a1c7f4
"""

from collections.abc import Sequence

from alembic import op

revision: str = "c6e1a8d3f5b2"
down_revision: str | tuple[str, ...] | None = "b5d2e8a1c7f4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "UPDATE tasks SET labels = json_insert(labels, '$[#]', 'regression')"
        " WHERE tier = 'regression' AND archived_on IS NULL"
        " AND NOT EXISTS (SELECT 1 FROM json_each(tasks.labels) WHERE value = 'regression')"
    )


def downgrade() -> None:
    pass
