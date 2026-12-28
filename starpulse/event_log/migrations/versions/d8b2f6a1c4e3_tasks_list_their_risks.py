"""Give each task a list of risks, null until a writer lists them.

Revision ID: d8b2f6a1c4e3
Revises: e5b9c3a7d1f4
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d8b2f6a1c4e3"
down_revision: str | tuple[str, ...] | None = "e5b9c3a7d1f4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("tasks", sa.Column("risks", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("tasks", "risks")  # no batch: rebuilding `tasks` would drop its triggers
