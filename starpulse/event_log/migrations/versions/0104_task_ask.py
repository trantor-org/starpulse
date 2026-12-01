"""Store each Task's ask for the operator on its row.

The column is added empty; the `ask-field` migration step appends the Events that give an open Needs attention Task the
ask its description's `## Needs attention` paragraph holds, and the fold fills the column from them. The release before
this one neither reads nor writes it.

Revision ID: 0104
Revises: 0103
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0104"
down_revision: str | tuple[str, ...] | None = "0103"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    if "ask" not in {column["name"] for column in sa.inspect(op.get_bind()).get_columns("starpulse_tasks")}:
        op.add_column("starpulse_tasks", sa.Column("ask", sa.JSON(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("starpulse_tasks") as batch:
        batch.drop_column("ask")
