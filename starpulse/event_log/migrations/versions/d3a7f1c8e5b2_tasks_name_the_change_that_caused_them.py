"""Keep each task's cause: the task or pull request a bug came from, null until a create or an edit names one.

Revision ID: d3a7f1c8e5b2
Revises: c4f8a2d6e1b9
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d3a7f1c8e5b2"
down_revision: str | tuple[str, ...] | None = "c4f8a2d6e1b9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("tasks", sa.Column("caused_by", sa.String(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("tasks") as batch:
        batch.drop_column("caused_by")
