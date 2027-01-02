"""Drop the three filing columns of `tasks`, which nothing reads or writes.

Their text is gone for good. A downgrade adds the columns back empty, as releases older than TASK-24337 select them.

Revision ID: c4e8a2f6b1d9
Revises: a3e7c1f9b5d2
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c4e8a2f6b1d9"
down_revision: str | tuple[str, ...] | None = "a3e7c1f9b5d2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None
renames_or_drops = True

_COLUMNS = ("adr_needed", "duplicate_search", "duplicate_resolution")


def upgrade() -> None:
    for column in _COLUMNS:
        op.drop_column("tasks", column)


def downgrade() -> None:
    for column in _COLUMNS:
        op.add_column("tasks", sa.Column(column, sa.Text(), nullable=False, server_default=""))
