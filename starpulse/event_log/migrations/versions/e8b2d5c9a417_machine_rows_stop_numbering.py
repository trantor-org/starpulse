"""Stop numbering machine rows.

`machine_tasks.seq` takes a default and loses its index, since this release neither reads nor writes it; the release
before it still does both, so a later one drops it. The column is altered, so the revision is marked `renames_or_drops`
and a rollback downgrades it.

Revision ID: e8b2d5c9a417
Revises: c1f4a8d27e93
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "e8b2d5c9a417"
down_revision: str | tuple[str, ...] | None = "c1f4a8d27e93"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None
renames_or_drops = True


def upgrade() -> None:
    with op.batch_alter_table("machine_tasks") as batch:
        batch.drop_index("ix_machine_tasks_seq")
        batch.alter_column("seq", existing_type=sa.Integer(), existing_nullable=False, server_default="0")


def downgrade() -> None:
    with op.batch_alter_table("machine_tasks") as batch:
        batch.alter_column("seq", existing_type=sa.Integer(), existing_nullable=False, server_default=None)
        batch.create_index("ix_machine_tasks_seq", ["seq"])
