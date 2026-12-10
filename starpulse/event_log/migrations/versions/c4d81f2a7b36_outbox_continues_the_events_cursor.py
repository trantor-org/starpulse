"""The outbox hands out the readers' cursors from here on, so its sequence starts where the `events` table's ended.

A cursor a reader already folded is an `events` id, so an outbox id below it would be skipped. The `events` table stays
for one release as `dead`, unread and unwritten, and a later revision drops it.

Revision ID: c4d81f2a7b36
Revises: c8e4a1d7b305
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c4d81f2a7b36"
down_revision: str | tuple[str, ...] | None = "c8e4a1d7b305"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _sequence(name: str) -> int | None:
    return op.get_bind().execute(sa.text("SELECT seq FROM sqlite_sequence WHERE name = :name"), {"name": name}).scalar()


def upgrade() -> None:
    ahead = _sequence("events") or 0
    if ahead <= (_sequence("event_outbox") or 0):
        return
    if _sequence("event_outbox") is None:
        op.execute(sa.text("INSERT INTO sqlite_sequence (name, seq) VALUES ('event_outbox', :seq)").bindparams(seq=ahead))
    else:
        op.execute(sa.text("UPDATE sqlite_sequence SET seq = :seq WHERE name = 'event_outbox'").bindparams(seq=ahead))


def downgrade() -> None:
    pass
