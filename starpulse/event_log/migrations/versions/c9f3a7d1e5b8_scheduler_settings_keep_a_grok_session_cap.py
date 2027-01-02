"""Keep, beside the other harnesses' session caps, the one an operator sets for Grok.

A store from before it holds none, so `starpulse.toml`'s cap holds. A rollback leaves the column, which the release
before ignores.

Revision ID: c9f3a7d1e5b8
Revises: e4b9c1f7a2d8
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c9f3a7d1e5b8"
down_revision: str | tuple[str, ...] | None = "e4b9c1f7a2d8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


#: Added in place with its rule on the column, so no row is rewritten and the table's other clauses stay.
_COLUMN = "session_cap_grok INTEGER CONSTRAINT ck_scheduler_settings_cap_grok CHECK (session_cap_grok > 0)"


def upgrade() -> None:
    present = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("scheduler_settings")}
    if "session_cap_grok" not in present:  # a rollback keeps the column, so this runs again over it
        op.execute(sa.text(f"ALTER TABLE scheduler_settings ADD COLUMN {_COLUMN}"))


def downgrade() -> None:
    """Leave the column: the release before ignores it, and dropping it needs the release that stopped using it."""
