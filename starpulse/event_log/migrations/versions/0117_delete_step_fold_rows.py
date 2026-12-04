"""Delete the stored per-step fold rows and per-step counting marks.

The release before this one reads neither view: ingest keeps each session's call totals (`calls`, `counted_calls`).
Only a store snapshot taken before this migration holds the deleted rows.

Revision ID: 0117
Revises: 0116
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0117"
down_revision: str | tuple[str, ...] | None = "0116"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    folds = sa.table("starpulse_signal_folds", sa.column("view"))
    op.get_bind().execute(sa.delete(folds).where(folds.c.view.in_(("steps", "counted_steps"))))


def downgrade() -> None:
    """Nothing to restore: no release a rollback can start reads the deleted rows."""
