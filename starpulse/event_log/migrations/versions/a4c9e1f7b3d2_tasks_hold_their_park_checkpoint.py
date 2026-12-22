"""Keep where each task's last park left its work and the next step, null until a park records one.

Revision ID: a4c9e1f7b3d2
Revises: c41d7e9a2b56
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a4c9e1f7b3d2"
down_revision: str | tuple[str, ...] | None = "c41d7e9a2b56"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("tasks", sa.Column("checkpoint", sa.JSON(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("tasks") as batch:
        batch.drop_column("checkpoint")
