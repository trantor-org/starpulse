"""Keep, on each session's binding, the model and effort that did most of its main-thread work.

A session that ended before it holds none, and one still running weighs only the steps its ledger had not yet settled and
those after: StarPulse keeps no signal past its fold. A rollback leaves the columns, which the release before ignores.

Revision ID: f1b6d9a3c7e4
Revises: b4c8e2a6d9f1
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "f1b6d9a3c7e4"
down_revision: str | tuple[str, ...] | None = "b4c8e2a6d9f1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("session_tasks", sa.Column("model", sa.String(), nullable=True))
    op.add_column("session_tasks", sa.Column("effort", sa.String(), nullable=True))


def downgrade() -> None:
    """Leave the columns: the release before ignores them, and dropping one needs the release that stopped using it."""
