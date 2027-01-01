"""`spend_weights` keeps each task's building profile, which its record and its cell's norm now go by.

Every stored weight is marked stale, so the `signal-folds` worker weighs each finished task, its cell's norm and its
record again at its start. A record with no weights (a task with a turn) is marked stale the same way, to be read again
(`norms._UNRECORDED`). The column holds '' for a row the release before writes. The downgrade marks the weights stale
again, so that release weighs each back, drops the records with no weights for it to read again, and leaves the column,
which it ignores.

Revision ID: a7c3e9b1d5f4
Revises: a9c4e2f7b1d6
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a7c3e9b1d5f4"
down_revision: str | tuple[str, ...] | None = "a9c4e2f7b1d6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("spend_weights", sa.Column("built", sa.String(), nullable=False, server_default=""))
    _weigh_again()
    op.execute(
        "UPDATE spend_records SET finished_on = strftime('%Y-%m-%d %H:%M:%f', finished_on, '+1 seconds') "
        "WHERE task_id NOT IN (SELECT task_id FROM spend_weights)"
    )


def downgrade() -> None:
    """Leave the column: the release before ignores it, and dropping one needs the release that stopped using it."""
    _weigh_again()
    op.execute("DELETE FROM spend_records WHERE task_id NOT IN (SELECT task_id FROM spend_weights)")


def _weigh_again() -> None:
    # a weight whose finish is not its task's is weighed again at the worker's start (`queries.unweighed`)
    op.execute("UPDATE spend_weights SET finished_on = strftime('%Y-%m-%d %H:%M:%f', finished_on, '+1 seconds')")
