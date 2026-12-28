"""Keep the folders a task's workspace was made in before, in `workspaces.earlier`. A downgrade leaves the column.

Revision ID: d7b3f9a1c5e2
Revises: d8b2f6a1c4e3
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d7b3f9a1c5e2"
down_revision: str | tuple[str, ...] | None = "d8b2f6a1c4e3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    if "earlier" not in {column["name"] for column in sa.inspect(op.get_bind()).get_columns("workspaces")}:
        op.add_column("workspaces", sa.Column("earlier", sa.JSON(), nullable=True))


def downgrade() -> None:
    """Leave the column: the release before ignores it."""
