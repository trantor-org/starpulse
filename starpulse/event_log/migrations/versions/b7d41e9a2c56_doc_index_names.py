"""The UUID and former ids of each doc in the doc index.

A doc named by either is found by a query, not by reading every doc file. A row has NULL until the next start reads its
file; a store stamped back and migrated again already holds the column. The release before this one ignores the column.

Revision ID: b7d41e9a2c56
Revises: e0dce0a84a28
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b7d41e9a2c56"
down_revision: str | tuple[str, ...] | None = "e0dce0a84a28"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    if "names" not in {column["name"] for column in sa.inspect(op.get_bind()).get_columns("starpulse_doc_index")}:
        op.add_column("starpulse_doc_index", sa.Column("names", sa.String(), nullable=True))


def downgrade() -> None:
    op.drop_column("starpulse_doc_index", "names")
