"""Keep why a run adapter instance cannot be read in `run_errors`.

The table starts empty: each adapter reports again on its next reading, and each stopped worker is found at the next
start of `contexts`. A downgrade leaves it, since the release before ignores it.

Revision ID: b3e7c1a9d5f2
Revises: b6e2f8a4c1d9
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b3e7c1a9d5f2"
down_revision: str | tuple[str, ...] | None = "b6e2f8a4c1d9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "run_errors",
        sa.Column("id", sa.String, primary_key=True),
        sa.Column("instance", sa.String, nullable=False),
        sa.Column("kind", sa.String, nullable=False),
        sa.Column("error", sa.String, nullable=False),
        sa.CheckConstraint("kind IN ('read', 'stopped')", name="ck_run_errors_kind"),
        sa.UniqueConstraint("instance", "kind", name="uq_run_errors_instance"),
        if_not_exists=True,  # a downgrade leaves the table
    )


def downgrade() -> None:
    """Leave the table: the release before ignores it."""
