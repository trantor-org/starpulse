"""Each doc row holds when it was archived, and each milestone row when it was created and archived, null for one that
was before this.

Revision ID: a8f2c6e1d4b7
Revises: b9d3f6a1c8e4
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a8f2c6e1d4b7"
down_revision: str | tuple[str, ...] | None = "b9d3f6a1c8e4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_ADDED = {"documents": ("archived_on",), "milestones": ("created_on", "archived_on")}


def upgrade() -> None:
    for table, columns in _ADDED.items():
        for column in columns:
            op.add_column(table, sa.Column(column, sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    for table, columns in _ADDED.items():
        with op.batch_alter_table(table) as batch:
            for column in columns:
                batch.drop_column(column)
