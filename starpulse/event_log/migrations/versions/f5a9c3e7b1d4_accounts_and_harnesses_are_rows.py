"""Each account and harness takes a row, which gives it the `id` the API answers.

Both tables start empty: accounts are named in settings, which no revision reads, so a server keeps their rows as it
starts.

Revision ID: f5a9c3e7b1d4
Revises: c4f8a2d6b9e1
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "f5a9c3e7b1d4"
down_revision: str | tuple[str, ...] | None = "c4f8a2d6b9e1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "accounts",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("harness", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.UniqueConstraint("harness", "name"),
        if_not_exists=True,
    )
    op.create_table(
        "harnesses",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("name", sa.String(), nullable=False, unique=True),
        if_not_exists=True,
    )


def downgrade() -> None:
    """Leave the tables: the release before ignores them, and dropping one needs the release that stopped using it."""
