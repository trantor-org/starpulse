"""Drop the dead `signal_folds` and `signal_fold_parts` tables.

The release before classed both dead and carried their ledgers into the ledgers bucket, so nothing reads or writes
them. Downgrade recreates both empty.

Revision ID: b6d2f81c4a37
Revises: d9a3e5b1c702
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b6d2f81c4a37"
down_revision: str | tuple[str, ...] | None = "d9a3e5b1c702"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    tables = sa.inspect(op.get_bind()).get_table_names()
    for table in ("signal_fold_parts", "signal_folds"):
        if table in tables:
            op.drop_table(table)


def downgrade() -> None:
    op.create_table(
        "signal_folds",
        sa.Column("id", sa.String(), primary_key=True, nullable=False),
        sa.Column("view", sa.String(), nullable=False),
        sa.Column("harness", sa.String(), nullable=False),
        sa.Column("session", sa.String(), nullable=False),
        sa.Column("first_at", sa.Float(), nullable=False),
        sa.Column("last_at", sa.Float(), nullable=False),
        sa.Column("folded_through", sa.Integer(), nullable=False),
        sa.Column("basis", sa.String(), nullable=False),
        sa.Column("result", sa.JSON(), nullable=False),
        sa.UniqueConstraint("view", "harness", "session"),
    )
    op.create_index("ix_signal_folds_last_at", "signal_folds", ["last_at"])
    op.create_index("ix_signal_folds_basis", "signal_folds", ["basis"])
    op.create_index("ix_signal_folds_through", "signal_folds", ["view", "folded_through"])
    op.create_index("ix_signal_folds_first_at", "signal_folds", ["first_at"])
    op.create_table(
        "signal_fold_parts",
        sa.Column("id", sa.String(), primary_key=True, nullable=False),
        sa.Column("view", sa.String(), nullable=False),
        sa.Column("harness", sa.String(), nullable=False),
        sa.Column("session", sa.String(), nullable=False),
        sa.Column("part", sa.Integer(), nullable=False),
        sa.Column("result", sa.JSON(), nullable=False),
        sa.UniqueConstraint("view", "harness", "session", "part"),
    )
