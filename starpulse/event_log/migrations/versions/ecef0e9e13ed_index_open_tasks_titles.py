"""Index the titles of the tasks that are not archived, which a create searches for an open task of its title.

Revision ID: ecef0e9e13ed
Revises: f3a8c1d6b9e4
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "ecef0e9e13ed"
down_revision: str | tuple[str, ...] | None = "f3a8c1d6b9e4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index("ix_tasks_live_title", "tasks", ["title", "id"], sqlite_where=sa.text("archived_on IS NULL"))


def downgrade() -> None:
    op.drop_index("ix_tasks_live_title", table_name="tasks")
