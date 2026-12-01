"""Keep the parts of a session's fold that only grow in a table of their own.

The ledger's settled rows and tail and the spend fold's settled steps move out of the whole JSON rows a fold rewrote, so
a fold writes what it added. A row still holding them inline is read as before and moves them out on its next fold, so
nothing is backfilled. The release before this one does not read the table, so after a rollback it folds a session
moved out on from an empty settled history: a rollback is not safe once a fold has run.

Revision ID: 0102
Revises: 0101
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0102"
down_revision: str | tuple[str, ...] | None = "0101"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "starpulse_signal_fold_parts",
        sa.Column("view", sa.String(), nullable=False),
        sa.Column("harness", sa.String(), nullable=False),
        sa.Column("session", sa.String(), nullable=False),
        sa.Column("part", sa.Integer(), nullable=False),
        sa.Column("result", sa.JSON(), nullable=False),
        sa.PrimaryKeyConstraint("view", "harness", "session", "part"),
        if_not_exists=True,
    )


def downgrade() -> None:
    raise NotImplementedError("the table is additive, not dropped")
