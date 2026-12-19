"""Each pull request's time moves into `pull_requests.updated_on`.

The new column is added and filled from the old one, which stays until a later release drops it, nullable, since this
release writes none. A downgrade copies the new column into the old one and takes the new one out.

Revision ID: c9a4e2f7b1d6
Revises: e2a9c4f7b1d8
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c9a4e2f7b1d6"
down_revision: str | tuple[str, ...] | None = "e2a9c4f7b1d8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None
renames_or_drops = True


def upgrade() -> None:
    op.add_column("pull_requests", sa.Column("updated_on", sa.String(), nullable=False, server_default=""))
    op.execute("UPDATE pull_requests SET updated_on = updated_at")
    with op.batch_alter_table("pull_requests") as batch:
        batch.alter_column("updated_on", existing_type=sa.String(), server_default=None)
        # the old column has no default, so a write naming only the new one would fail while it refused NULL
        batch.alter_column("updated_at", existing_type=sa.String(), nullable=True)


def downgrade() -> None:
    op.execute("UPDATE pull_requests SET updated_at = updated_on")
    with op.batch_alter_table("pull_requests") as batch:
        batch.alter_column("updated_at", existing_type=sa.String(), nullable=False)
        batch.drop_column("updated_on")
