"""Keep, beside the account pick, what a task does when its account runs out of usage.

A store from before it holds `SWITCH`, the behaviour it had. A rollback leaves the column, which the release before
ignores.

Revision ID: c4a9e2f7b1d6
Revises: b8f3d5a1c7e4
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c4a9e2f7b1d6"
down_revision: str | tuple[str, ...] | None = "b8f3d5a1c7e4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


#: Added in place, so the table's other clauses stay as the revisions before this one declared them.
_COLUMN = (
    "account_out_of_usage VARCHAR NOT NULL DEFAULT 'SWITCH' CONSTRAINT ck_scheduler_settings_account_out_of_usage "
    "CHECK (account_out_of_usage IN ('SWITCH', 'PAUSE'))"
)


def upgrade() -> None:
    present = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("scheduler_settings")}
    if "account_out_of_usage" not in present:  # a rollback keeps the column, so this runs again over it
        op.execute(sa.text(f"ALTER TABLE scheduler_settings ADD COLUMN {_COLUMN}"))


def downgrade() -> None:
    """Leave the column: the release before ignores it, and dropping it needs the release that stopped using it."""
