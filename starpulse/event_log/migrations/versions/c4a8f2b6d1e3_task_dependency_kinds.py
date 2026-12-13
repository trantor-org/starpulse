"""Store which of a Task's dependencies are an incident's park, and the incident's source.

Additive: a Task stored before it holds none, so each of its dependencies reads as a plain one, and the release before
this one neither reads nor writes the column.

Revision ID: c4a8f2b6d1e3
Revises: c9f4a2e7b816
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c4a8f2b6d1e3"
down_revision: str | tuple[str, ...] | None = "c9f4a2e7b816"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    held = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("tasks")}
    if "dependency_kinds" not in held:
        op.add_column("tasks", sa.Column("dependency_kinds", sa.JSON(), nullable=False, server_default="{}"))


def downgrade() -> None:
    op.execute(
        'ALTER TABLE "tasks" DROP COLUMN "dependency_kinds"'
    )  # a batch rebuild would lose the expression indexes
