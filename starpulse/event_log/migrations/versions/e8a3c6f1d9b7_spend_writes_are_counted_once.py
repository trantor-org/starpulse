"""Keep the id of each spend write for a day, so the writer counts one sent again once.

A rollback leaves the table, which the release before ignores.

Revision ID: e8a3c6f1d9b7
Revises: b3f8d1a6c9e4
"""

from collections.abc import Sequence

from alembic import op

revision: str = "e8a3c6f1d9b7"
down_revision: str | tuple[str, ...] | None = "b3f8d1a6c9e4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create the table unless a rollback left it."""
    op.execute("CREATE TABLE IF NOT EXISTS spend_writes (id VARCHAR NOT NULL, at DATETIME NOT NULL, PRIMARY KEY (id))")
    op.execute("CREATE INDEX IF NOT EXISTS ix_spend_writes_at ON spend_writes (at)")


def downgrade() -> None:
    """Leave the table: the release before ignores it, and dropping it needs the release that stopped using it."""
