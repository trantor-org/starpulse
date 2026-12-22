"""Hold, in each `task_spend` row, the part of it that was a session's opening step.

A session's opening step is its first main-thread request, which writes its base context. Each `opening_*` column is that
part of the row's column of the same name, so the row's totals still hold it; rows written before the columns hold none.
A rollback leaves the columns, which the release before ignores.

Revision ID: b6d1f8a3c5e9
Revises: b6e1f3a8c942
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b6d1f8a3c5e9"
down_revision: str | tuple[str, ...] | None = "b6e1f3a8c942"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_COUNTS = ("steps", "input", "output", "cache_read", "cache_write")


def upgrade() -> None:
    for name in _COUNTS:
        op.add_column("task_spend", sa.Column(f"opening_{name}", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("task_spend", sa.Column("opening_wte", sa.Float(), nullable=False, server_default="0"))


def downgrade() -> None:
    """Leave the columns: the release before ignores them, and dropping one needs the release that stopped using it."""
