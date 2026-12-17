"""Keep each pull request's verdict record beside its forge fields.

Revision ID: b3e9d1a7c5f2
Revises: a1f5c8e2d7b4
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b3e9d1a7c5f2"
down_revision: str | tuple[str, ...] | None = "a1f5c8e2d7b4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("pull_requests", sa.Column("verdict", sa.JSON(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("pull_requests") as batch:
        batch.drop_column("verdict")
