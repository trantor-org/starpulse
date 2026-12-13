"""Drop `machine_tasks.seq`.

The release before this one neither reads nor writes it: `e8b2d5c9a417` gave it a default and dropped its index. The
revision drops a column, so it is marked `renames_or_drops` and a rollback downgrades it.

Revision ID: a3f9c6d1e8b4
Revises: c5e1a9d3f7b2
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a3f9c6d1e8b4"
down_revision: str | tuple[str, ...] | None = "c5e1a9d3f7b2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None
renames_or_drops = True


def upgrade() -> None:
    with op.batch_alter_table("machine_tasks") as batch:
        batch.drop_column("seq")


def downgrade() -> None:
    with op.batch_alter_table("machine_tasks") as batch:
        batch.add_column(sa.Column("seq", sa.Integer(), nullable=False, server_default="0"))
