"""Each doc, milestone, machine and policy row holds who created it and who last changed it, and each task who last
changed it, "" for a row written before this.

Revision ID: e2a9c4f7b1d8
Revises: e3a7c1f9b5d8
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "e2a9c4f7b1d8"
down_revision: str | tuple[str, ...] | None = "e3a7c1f9b5d8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: Per table, the columns it gains: a task already holds `created_by`.
_ADDED = {
    "tasks": ("updated_by",),
    "documents": ("created_by", "updated_by"),
    "milestones": ("created_by", "updated_by"),
    "machines": ("created_by", "updated_by"),
    "policies": ("created_by", "updated_by"),
}


def upgrade() -> None:
    for table, columns in _ADDED.items():
        for column in columns:
            op.add_column(table, sa.Column(column, sa.String(), nullable=False, server_default=""))


def downgrade() -> None:
    for table, columns in _ADDED.items():
        with op.batch_alter_table(table) as batch:
            for column in columns:
                batch.drop_column(column)
