"""Keep, on each session's binding, why the session started.

A session bound before it holds none. A rollback leaves the column, which the release before ignores.

Revision ID: b7f2d4a9c6e3
Revises: e7b2c9d4a1f6
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b7f2d4a9c6e3"
down_revision: str | tuple[str, ...] | None = "e7b2c9d4a1f6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("session_tasks", sa.Column("reason", sa.String(), nullable=True))


def downgrade() -> None:
    """Leave the column: the release before ignores it, and dropping it needs the release that stopped using it."""
