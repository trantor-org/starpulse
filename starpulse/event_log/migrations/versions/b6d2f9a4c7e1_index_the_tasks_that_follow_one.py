"""Index `tasks` by the task each follows.

Revision ID: b6d2f9a4c7e1
Revises: d7b3f9a1c5e2
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b6d2f9a4c7e1"
down_revision: str | tuple[str, ...] | None = "d7b3f9a1c5e2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index("ix_tasks_follows", "tasks", ["follows"], sqlite_where=sa.text("follows IS NOT NULL"))


def downgrade() -> None:
    op.drop_index("ix_tasks_follows", table_name="tasks")
