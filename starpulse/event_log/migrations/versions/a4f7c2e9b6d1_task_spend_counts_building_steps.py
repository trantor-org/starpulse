"""Hold, in each `task_spend` row, the part of it that was the main session building outside a review round.

Each `building_*` column is that part of the row's column of the same name, so the row's totals still hold it; rows written
before the columns hold none. A rollback leaves the columns, which the release before ignores.

Revision ID: a4f7c2e9b6d1
Revises: b9f4d1c7e3a5
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a4f7c2e9b6d1"
down_revision: str | tuple[str, ...] | None = "b9f4d1c7e3a5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_COUNTS = ("steps", "input", "output", "cache_read", "cache_write")


def upgrade() -> None:
    for name in _COUNTS:
        op.add_column("task_spend", sa.Column(f"building_{name}", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("task_spend", sa.Column("building_wte", sa.Float(), nullable=False, server_default="0"))


def downgrade() -> None:
    """Leave the columns: the release before ignores them, and dropping one needs the release that stopped using it."""
