"""A kept harness config holds its usage period and, for a monthly one, the day it resets on.

Both columns are nullable, so a row kept before this reads as declaring none, and the release before names its columns
and so never sees them.

Revision ID: b8f3d5a1c7e4
Revises: a7e1c4d9b2f6
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b8f3d5a1c7e4"
down_revision: str | tuple[str, ...] | None = "a7e1c4d9b2f6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("harness_config") as harness:
        harness.add_column(sa.Column("usage_period", sa.String))
        harness.add_column(sa.Column("reset_day", sa.Integer))
        harness.create_check_constraint(
            "ck_harness_config_usage_period", "usage_period IN ('FIVE_HOUR_WEEKLY', 'WEEKLY', 'MONTHLY')"
        )


def downgrade() -> None:
    with op.batch_alter_table("harness_config") as harness:
        harness.drop_constraint("ck_harness_config_usage_period", type_="check")
        harness.drop_column("reset_day")
        harness.drop_column("usage_period")
