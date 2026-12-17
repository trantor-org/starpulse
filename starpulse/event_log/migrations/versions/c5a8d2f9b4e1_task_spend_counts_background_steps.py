"""Count, in each `task_spend` row, the steps that were background calls.

A background call is a request Claude Code's harness makes beside the work, with no subagent behind it (a prompt
suggestion, a session title). The column holds how many of the row's `steps` were one; rows written before it count none.
A rollback leaves the column, which the release before ignores.

Revision ID: c5a8d2f9b4e1
Revises: b3e9d1a7c5f2
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c5a8d2f9b4e1"
down_revision: str | tuple[str, ...] | None = "b3e9d1a7c5f2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("task_spend", sa.Column("background", sa.Integer(), nullable=False, server_default="0"))


def downgrade() -> None:
    """Leave the column: the release before ignores it, and dropping one needs the release that stopped using it."""
