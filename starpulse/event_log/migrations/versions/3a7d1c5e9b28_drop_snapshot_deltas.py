"""Drop the `snapshot_deltas` table the Board's live changes no longer use.

The release before this one neither reads nor writes it, and classes it dead. Downgrade recreates it empty.

Revision ID: 3a7d1c5e9b28
Revises: 9d2e4b6a1c85
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "3a7d1c5e9b28"
down_revision: str | tuple[str, ...] | None = "9d2e4b6a1c85"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_table("snapshot_deltas", if_exists=True)


def downgrade() -> None:
    op.create_table(
        "snapshot_deltas",
        sa.Column("id", sa.String(), primary_key=True, nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("data", sa.JSON(), nullable=False),
        sa.UniqueConstraint("seq"),
    )
