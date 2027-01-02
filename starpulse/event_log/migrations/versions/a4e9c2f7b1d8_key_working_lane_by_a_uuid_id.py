"""`working_lane` is keyed by a UUID `id`, as every table is, and keeps its `state_id` unique.

The table is made anew around its stored row. `id` defaults to a UUIDv7, so the triggers that fill the table, which name
`state_id` alone, stay as they are, and a reader of `state_id`, the release before too, reads it as before. The revision
is marked, as it drops the table: a rollback runs `downgrade`.

Revision ID: a4e9c2f7b1d8
Revises: d7b2e4a9c1f5
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a4e9c2f7b1d8"
down_revision: str | tuple[str, ...] | None = "d7b2e4a9c1f5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None
renames_or_drops = True

#: A UUIDv7 as a column default: the millisecond it is made at, then random digits.
_MS = "printf('%012x', CAST(unixepoch('now', 'subsec') * 1000 AS INTEGER))"
_UUID7 = (
    f"lower(substr({_MS}, 1, 8) || '-' || substr({_MS}, 9) || '-7' || substr(hex(randomblob(2)), 2) || '-a' ||"
    " substr(hex(randomblob(2)), 2) || '-' || hex(randomblob(6)))"
)


def _rebuild(*columns: sa.Column) -> None:
    """Make `working_lane` anew with `columns`, carrying its row over."""
    bind = op.get_bind()
    rows = [dict(row) for row in bind.execute(sa.text("SELECT state_id FROM working_lane")).mappings()]
    # not renamed into place: SQLite refuses a rename while a view names the table that is gone
    op.drop_table("working_lane")
    op.create_table("working_lane", *columns)
    if rows:
        bind.execute(sa.text("INSERT INTO working_lane (state_id) VALUES (:state_id)"), rows)


def upgrade() -> None:
    _rebuild(
        sa.Column("id", sa.String(36), primary_key=True, server_default=sa.text(f"({_UUID7})")),
        sa.Column("state_id", sa.String(36), nullable=False, unique=True),
    )


def downgrade() -> None:
    _rebuild(sa.Column("state_id", sa.String(36), primary_key=True))
