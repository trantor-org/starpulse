"""Drop the table that held the Board writer's encoded snapshot.

The release before this one no longer reads or writes it, and classes it dead.

This revision and 0117 both merged as 0117, so a store stamped 0117 may have run only this drop: it deletes 0117's
rows again.

Revision ID: 0118
Revises: 0117
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0118"
down_revision: str | tuple[str, ...] | None = "0117"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_table("starpulse_snapshots", if_exists=True)
    folds = sa.table("starpulse_signal_folds", sa.column("view"))
    op.get_bind().execute(sa.delete(folds).where(folds.c.view.in_(("steps", "counted_steps"))))


def downgrade() -> None:
    """The table comes back empty: its row was a stale encoded snapshot."""
    op.create_table(
        "starpulse_snapshots",
        sa.Column("view", sa.String, primary_key=True),
        sa.Column("seq", sa.Integer, nullable=False),
        sa.Column("body", sa.LargeBinary, nullable=False),
        sa.Column("gzipped", sa.LargeBinary),
        sa.Column("stored_at", sa.Float, nullable=False),
    )
