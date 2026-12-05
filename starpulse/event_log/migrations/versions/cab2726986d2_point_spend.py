"""Spend per Trajectory point, and the spend each daily report row's moves ended.

Additive: `starpulse_stays.spend` keeps what it holds and no earlier history is converted.

Revision ID: cab2726986d2
Revises: 0d12b4b14b75
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "cab2726986d2"
down_revision: str | tuple[str, ...] | None = "0d12b4b14b75"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "starpulse_point_spend",
        sa.Column("id", sa.String(), primary_key=True, nullable=False),
        sa.Column("task_id", sa.String(), nullable=False),
        sa.Column("at", sa.Float(), nullable=False),
        sa.Column("model", sa.String(), nullable=False),
        sa.Column("effort", sa.String(), nullable=False),
        sa.Column("steps", sa.Integer(), nullable=False),
        sa.Column("input", sa.Integer(), nullable=False),
        sa.Column("output", sa.Integer(), nullable=False),
        sa.Column("cache_read", sa.Integer(), nullable=False),
        sa.Column("cache_write", sa.Integer(), nullable=False),
        sa.Column("wte", sa.Float(), nullable=False),
        sa.UniqueConstraint("task_id", "at", "model", "effort"),
        if_not_exists=True,
    )
    held = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("starpulse_daily_report")}
    for name, kind in (("steps", sa.Integer()), ("wte", sa.Float())):
        if name not in held:
            op.add_column("starpulse_daily_report", sa.Column(name, kind, nullable=False, server_default="0"))


def downgrade() -> None:
    """The table and columns are additive, so a downgrade keeps them."""
