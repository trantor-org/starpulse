"""Drop the dead `learned_steps` table.

Nothing writes or reads it (a pushed workflow's steps live in memory) and it holds no rows. Downgrade recreates it empty.

Revision ID: b3d7f1a5c902
Revises: b8f3a6d2c914
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b3d7f1a5c902"
down_revision: str | tuple[str, ...] | None = "b8f3a6d2c914"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    if "learned_steps" in sa.inspect(op.get_bind()).get_table_names():
        op.drop_table("learned_steps")


def downgrade() -> None:
    op.create_table(
        "learned_steps",
        sa.Column("id", sa.String(), primary_key=True, nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False, unique=True),
        sa.Column("workflow", sa.String(), nullable=False),
        sa.Column("step", sa.String(), nullable=False),
        sa.Column("depends", sa.Text(), nullable=False),
    )
    op.create_index("ux_learned_steps", "learned_steps", ["workflow", "step"], unique=True)
