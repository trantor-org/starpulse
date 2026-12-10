"""Drop the leases table.

The release before this one neither reads nor writes it, and classes it dead.

Revision ID: a7c4e91f3b26
Revises: a8d4c2e6f0b1
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a7c4e91f3b26"
down_revision: str | tuple[str, ...] | None = "a8d4c2e6f0b1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_table("leases", if_exists=True)


def downgrade() -> None:
    """The table comes back empty: nothing read the rows it held."""
    op.create_table(
        "leases",
        sa.Column("id", sa.String, primary_key=True),
        sa.Column("name", sa.String, nullable=False, unique=True),
        sa.Column("holder", sa.Integer, nullable=False),
        sa.Column("taken_at", sa.Float, nullable=False),
    )
