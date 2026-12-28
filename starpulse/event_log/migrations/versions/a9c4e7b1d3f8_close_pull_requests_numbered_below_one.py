"""Close each stored pull request numbered below 1, which no forge holds: a read of one is refused every time, and only
open records are read after a rule change.

The row stays, since the release before still reads the table.

Revision ID: a9c4e7b1d3f8
Revises: ecef0e9e13ed
"""

from collections.abc import Sequence

from alembic import op

revision: str = "a9c4e7b1d3f8"
down_revision: str | tuple[str, ...] | None = "ecef0e9e13ed"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("UPDATE pull_requests SET state = 'CLOSED' WHERE number < 1")


def downgrade() -> None:
    """A closed record is not reopened: no forge holds its pull request."""
