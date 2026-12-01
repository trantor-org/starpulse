"""Drop the Task row's open-dependencies count: nothing reads or writes it.

The release before this one no longer writes the column, so a downgrade adds it back holding 0.

Revision ID: 0102
Revises: 0101
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0102"
down_revision: str | tuple[str, ...] | None = "0101"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("ALTER TABLE starpulse_tasks DROP COLUMN open_dependencies")


def downgrade() -> None:
    op.add_column("starpulse_tasks", sa.Column("open_dependencies", sa.Integer(), nullable=False, server_default="0"))
