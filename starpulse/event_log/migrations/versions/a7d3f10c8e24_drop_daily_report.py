"""Drop the daily_report table.

The release before this one neither reads nor writes it, and classes it dead.

Revision ID: a7d3f10c8e24
Revises: e2b8d4f6a1c3
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a7d3f10c8e24"
down_revision: str | tuple[str, ...] | None = "e2b8d4f6a1c3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_table("daily_report", if_exists=True)


def downgrade() -> None:
    """The table comes back empty: nothing read the rows it held."""
    op.create_table(
        "daily_report",
        sa.Column("id", sa.String, primary_key=True),
        sa.Column("machine", sa.String, nullable=False),
        sa.Column("day", sa.String, nullable=False),
        sa.Column("from_state", sa.String, nullable=False),
        sa.Column("to_state", sa.String, nullable=False),
        sa.Column("count", sa.Integer, nullable=False, server_default="0"),
        sa.Column("seconds", sa.Float, nullable=False, server_default="0"),
        sa.Column("steps", sa.Integer, nullable=False, server_default="0"),
        sa.Column("wte", sa.Float, nullable=False, server_default="0"),
        sa.UniqueConstraint("machine", "day", "from_state", "to_state"),
    )
