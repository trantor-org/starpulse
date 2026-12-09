"""Delete the settled rows of the sessions whose `ledger` fold holds no `done`: their `ledger` parts and the `rows` a
release before the parts kept in the fold itself.

A session's settled rows are summed into `done` as they settle, bound or not, and none is kept for a binding that may
land later. The `cost` and `calls` folds of these sessions stay as they were, so no view changes. The rows are not
recoverable: a session of them that exports again sums only what settles after this, and a rollback to the release
before this one sums the settled rows it finds, so the one before this is the oldest it may reach.

Revision ID: 9d2e4b6a1c85
Revises: c1f8d3a95b2e
"""

from collections.abc import Sequence

from alembic import op

revision: str = "9d2e4b6a1c85"
down_revision: str | tuple[str, ...] | None = "c1f8d3a95b2e"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "DELETE FROM signal_fold_parts WHERE view = 'ledger' AND (harness, session) IN"
        " (SELECT harness, session FROM signal_folds WHERE view = 'ledger' AND json_extract(result, '$.done') IS NULL)"
    )
    op.execute(
        "UPDATE signal_folds SET result = json_set(result, '$.rows', json('[]')) WHERE view = 'ledger'"
        " AND json_extract(result, '$.done') IS NULL AND json_array_length(result, '$.rows') > 0"
    )


def downgrade() -> None:
    """The rows are not restored: nothing reads them."""
