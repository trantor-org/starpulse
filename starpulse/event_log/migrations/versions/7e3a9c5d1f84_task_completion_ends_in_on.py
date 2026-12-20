"""Each Task's completion time moves into `tasks.completed_on`.

The new column is added and filled from the old one, which stays until a later release drops it. A downgrade copies the
new column into the old one and takes the new one out.

Revision ID: 7e3a9c5d1f84
Revises: d2b6f9a4c8e1
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "7e3a9c5d1f84"
down_revision: str | tuple[str, ...] | None = "d2b6f9a4c8e1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None
renames_or_drops = True


def upgrade() -> None:
    op.add_column("tasks", sa.Column("completed_on", sa.DateTime(), nullable=True))
    op.execute("UPDATE tasks SET completed_on = completed_at")


def downgrade() -> None:
    op.execute("UPDATE tasks SET completed_at = completed_on")
    op.drop_column("tasks", "completed_on")
