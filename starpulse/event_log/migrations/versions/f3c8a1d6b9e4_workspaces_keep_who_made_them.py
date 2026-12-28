"""Keep the accounts whose machines made a task's folders, in `workspaces.made_by`. A downgrade leaves the column.

Revision ID: f3c8a1d6b9e4
Revises: d4b7e1a9c3f5
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "f3c8a1d6b9e4"
down_revision: str | tuple[str, ...] | None = "d4b7e1a9c3f5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("workspaces", sa.Column("made_by", sa.JSON(), nullable=True))


def downgrade() -> None:
    """Leave the column: the release before ignores it."""
