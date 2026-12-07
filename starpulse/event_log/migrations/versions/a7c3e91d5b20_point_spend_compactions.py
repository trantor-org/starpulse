"""How many times the task's session compacted at each Trajectory point (`point_spend.compactions`).

A point stored before this column counts none: the compactions it saw were not kept, and nothing backfills them.

Revision ID: a7c3e91d5b20
Revises: 6f1c9e2a7d34
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a7c3e91d5b20"
down_revision: str | tuple[str, ...] | None = "6f1c9e2a7d34"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    if "compactions" not in {column["name"] for column in sa.inspect(op.get_bind()).get_columns("point_spend")}:
        op.add_column("point_spend", sa.Column("compactions", sa.Integer(), nullable=False, server_default="0"))


def downgrade() -> None:
    with op.batch_alter_table("point_spend") as batch:
        batch.drop_column("compactions")
