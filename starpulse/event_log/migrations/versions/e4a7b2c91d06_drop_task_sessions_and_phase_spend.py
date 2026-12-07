"""Drop the retired `task_sessions` and `task_phase_spend` tables and the `spend` fold's rows and parts.

A task's spend reads its Stays' running totals, so nothing reads either table or the `spend` fold. The other views'
rows stay. Downgrade recreates the tables empty; the `spend` fold is gone from the code, so nothing refolds it.

Revision ID: e4a7b2c91d06
Revises: a7c3e91d5b20
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "e4a7b2c91d06"
down_revision: str | tuple[str, ...] | None = "a7c3e91d5b20"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    tables = sa.inspect(op.get_bind()).get_table_names()
    for table in ("signal_fold_parts", "signal_folds"):
        if table in tables:
            op.execute(sa.text(f"DELETE FROM {table} WHERE view = 'spend'"))
    for table in ("task_sessions", "task_phase_spend"):
        if table in tables:
            op.drop_table(table)


def downgrade() -> None:
    op.create_table(
        "task_sessions",
        sa.Column("id", sa.String(), primary_key=True, nullable=False),
        sa.Column("task", sa.String(), nullable=False),
        sa.Column("harness", sa.String(), nullable=False),
        sa.Column("session", sa.String(), nullable=False),
        sa.UniqueConstraint("task", "harness", "session"),
    )
    op.create_index("ix_task_sessions_session", "task_sessions", ["harness", "session"])
    op.create_table(
        "task_phase_spend",
        sa.Column("id", sa.String(), primary_key=True, nullable=False),
        sa.Column("task", sa.String(), nullable=False),
        sa.Column("phase", sa.String(), nullable=False),
        sa.Column("profile", sa.String(), nullable=False),
        sa.Column("wte", sa.Float(), nullable=False),
        sa.Column("last_at", sa.Float(), nullable=False),
        sa.Column("row", sa.JSON(), nullable=False),
        sa.UniqueConstraint("task", "phase"),
    )
    op.create_index("ix_task_phase_spend_peers", "task_phase_spend", ["task", "last_at", "phase", "profile", "wte"])
