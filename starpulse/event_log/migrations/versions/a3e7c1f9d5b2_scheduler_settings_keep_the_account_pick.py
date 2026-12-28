"""Keep, beside the scheduler's settings, which account takes the next session.

A store from before it holds closest refresh, the behaviour it had. A rollback leaves the columns, which the release
before ignores.

Revision ID: a3e7c1f9d5b2
Revises: a9c4e7b1d3f8
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a3e7c1f9d5b2"
down_revision: str | tuple[str, ...] | None = "a9c4e7b1d3f8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


#: Each column with its whole definition. It is added in place, so the table's other clauses stay as the revisions
#: before this one declared them, which their downgrades read.
_COLUMNS = (
    "account_rule VARCHAR NOT NULL DEFAULT 'closestRefresh' CONSTRAINT ck_scheduler_settings_account_rule "
    "CHECK (account_rule IN ('closestRefresh', 'highWater', 'roundRobin', 'manualTarget'))",
    "account_high_water_percent INTEGER NOT NULL DEFAULT 95 CONSTRAINT ck_scheduler_settings_account_high_water "
    "CHECK (account_high_water_percent >= 1 AND account_high_water_percent <= 100)",
    "account_target VARCHAR NOT NULL DEFAULT ''",
    "account_turn VARCHAR NOT NULL DEFAULT ''",
)


def upgrade() -> None:
    present = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("scheduler_settings")}
    for definition in _COLUMNS:
        if definition.split()[0] not in present:  # a rollback keeps the column, so this runs again over it
            op.execute(sa.text(f"ALTER TABLE scheduler_settings ADD COLUMN {definition}"))


def downgrade() -> None:
    """Leave the columns: the release before ignores them, and dropping one needs the release that stopped using it."""
