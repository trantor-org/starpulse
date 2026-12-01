"""Store each Task's Start Criteria on its row.

The column is added empty; the `start-criteria-field` migration step appends the Events that give an open Task the
criteria its description's `## Start Criteria` block names, and the fold fills the column from them. The release before
this one neither reads nor writes it.

Revision ID: 0103
Revises: 0102
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0103"
down_revision: str | tuple[str, ...] | None = "0102"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    if "start_criteria" not in {column["name"] for column in sa.inspect(op.get_bind()).get_columns("starpulse_tasks")}:
        op.add_column("starpulse_tasks", sa.Column("start_criteria", sa.JSON(), nullable=False, server_default="[]"))


def downgrade() -> None:
    with op.batch_alter_table("starpulse_tasks") as batch:
        batch.drop_column("start_criteria")
