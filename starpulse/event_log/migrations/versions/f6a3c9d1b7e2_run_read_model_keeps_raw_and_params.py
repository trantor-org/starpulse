"""Add `raw` and `params` to the Run read model's `runs`, which a Jobs row draws and no column held.

Both are nullable and nothing in the release before reads them. A step's `raw` lives in the `steps` JSON, so it needs no
column. Rows already folded keep neither until `starpulse refold-runs` folds the history again. A rollback leaves the
columns, which the release before ignores.

Revision ID: f6a3c9d1b7e2
Revises: e4b7c1d9a2f6
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "f6a3c9d1b7e2"
down_revision: str | tuple[str, ...] | None = "e4b7c1d9a2f6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("runs") as batch:
        batch.add_column(sa.Column("raw", sa.String(), nullable=True))
        batch.add_column(sa.Column("params", sa.JSON(), nullable=True))


def downgrade() -> None:
    """Leave the columns: the release before ignores them, and dropping one needs the release that stopped using it."""
