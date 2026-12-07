"""Delete the settled `ledger` parts of the sessions whose `ledger` fold holds `done`.

A session holding `done` has its settled rows summed there, and the release before this one reads none of its parts,
so no view reads these rows. A session with no `done` yet keeps its parts until its next export converts it. The rows
are not recoverable.

Revision ID: 3a9e5c71d4b8
Revises: 457db0776d1c
"""

from collections.abc import Sequence

from alembic import op

revision: str = "3a9e5c71d4b8"
down_revision: str | tuple[str, ...] | None = "457db0776d1c"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "DELETE FROM signal_fold_parts WHERE view = 'ledger' AND (harness, session) IN"
        " (SELECT harness, session FROM signal_folds WHERE view = 'ledger' AND json_extract(result, '$.done') IS NOT NULL)"
    )


def downgrade() -> None:
    """The rows are not restored: nothing reads them."""
