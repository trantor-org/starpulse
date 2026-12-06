"""When each session's task was dispatched (`session_tasks.at`), the claim time the ledger splits spend phases at.

Revision ID: d5f2a9c1b7e3
Revises: 8c1f5a7d2e94
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d5f2a9c1b7e3"
down_revision: str | tuple[str, ...] | None = "8c1f5a7d2e94"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    if "at" not in {column["name"] for column in sa.inspect(op.get_bind()).get_columns("session_tasks")}:
        op.add_column("session_tasks", sa.Column("at", sa.Float(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("session_tasks") as batch:
        batch.drop_column("at")
