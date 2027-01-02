"""A doc keeps the retry key its create was sent under.

`documents` gains `request_key`, null for a doc filed with none, so that a create sent again after a restart is known by
its key rather than by its title.

Revision ID: d7b2e4a9c1f5
Revises: c7e1a4f9b2d5
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d7b2e4a9c1f5"
down_revision: str | tuple[str, ...] | None = "c7e1a4f9b2d5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("documents", sa.Column("request_key", sa.String(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("documents") as batch:
        batch.drop_column("request_key")
