"""The index of the members records.

A task's split-out members are found by walking the Tasks that hold a members record, not every Task.
The release before this one ignores the index.

Revision ID: 0119
Revises: 0118
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0119"
down_revision: str | tuple[str, ...] | None = "0118"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index(
        "ix_starpulse_tasks_members",
        "starpulse_tasks",
        ["id", "members"],
        sqlite_where=sa.text("members != '{}'"),
        if_not_exists=True,
    )


def downgrade() -> None:
    op.drop_index("ix_starpulse_tasks_members", "starpulse_tasks")
