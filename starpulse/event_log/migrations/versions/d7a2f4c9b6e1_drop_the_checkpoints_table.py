"""Drop the dead `checkpoints` table.

The release before this one neither reads nor writes it, and classes it dead: each reader resumes from its JetStream
durable consumer. Downgrade recreates it empty, which a rollback of one release reads nothing from. A deeper downgrade
no longer gets back the `migrations.*` rows `6b2e9f41c7d3` kept there, so it restores no old policy document.

Revision ID: d7a2f4c9b6e1
Revises: c3e9a7f1d5b8
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d7a2f4c9b6e1"
down_revision: str | tuple[str, ...] | None = "c3e9a7f1d5b8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_table("checkpoints", if_exists=True)


def downgrade() -> None:
    op.create_table(
        "checkpoints",
        sa.Column("name", sa.String(), primary_key=True, nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("state", sa.JSON(none_as_null=True), nullable=True),
        sa.Column("saved_at", sa.Float(), nullable=False),
    )
