"""The event outbox takes a UUID primary key `id`; its integer position becomes the unique `seq` the drain orders by.

A migrated row's id derives from its `event_id`. A downgrade takes the integer back from `seq`, and keeps an id the
upgrade could not derive again (one the release wrote) in a nullable `uuid` column the next upgrade reads.

Revision ID: 4e8b2d6f1a93
Revises: a7d2c4e6f018
"""

import uuid
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "4e8b2d6f1a93"
down_revision: str | tuple[str, ...] | None = "a7d2c4e6f018"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None
renames_or_drops = True


_MARK = "event_outbox.head"


def _derived(event_id: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"event_outbox:{event_id}"))


def _held(columns: str) -> list:
    return list(op.get_bind().execute(sa.text(f"SELECT {columns} FROM event_outbox_old ORDER BY 1")))  # noqa: S608


def upgrade() -> None:
    op.rename_table("event_outbox", "event_outbox_old")
    ahead = op.get_bind().execute(sa.text("SELECT seq FROM sqlite_sequence WHERE name = 'event_outbox_old'")).scalar()
    kept = "uuid" in {c["name"] for c in sa.inspect(op.get_bind()).get_columns("event_outbox_old")}
    rows = _held("id, stream, event_id, fields, at" + (", uuid" if kept else ""))
    op.create_table(
        "event_outbox",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("seq", sa.Integer(), nullable=False, unique=True),
        sa.Column("stream", sa.String(), nullable=False),
        sa.Column("event_id", sa.String(), nullable=False, unique=True),
        sa.Column("fields", sa.JSON(), nullable=False),
        sa.Column("at", sa.Float(), nullable=True),
    )
    insert = sa.text(
        "INSERT INTO event_outbox (id, seq, stream, event_id, fields, at) VALUES (:id, :seq, :s, :e, :f, :at)"
    )
    for seq, stream, event_id, fields, at, *minted in rows:
        values = {
            "id": (minted and minted[0]) or _derived(event_id),
            "seq": seq,
            "s": stream,
            "e": event_id,
            "f": fields,
            "at": at,
        }
        op.get_bind().execute(insert, values)
    op.drop_table("event_outbox_old")
    if (ahead or 0) > max((row[0] for row in rows), default=0):  # the stream's cursor is past every row left
        op.get_bind().execute(
            sa.text(
                "INSERT INTO settings (id, key, value, updated_at) VALUES (:id, :k, :v, 0) ON CONFLICT (key) DO NOTHING"
            ),
            {"id": str(uuid.uuid7()), "k": _MARK, "v": str(ahead)},
        )


def downgrade() -> None:
    op.rename_table("event_outbox", "event_outbox_old")
    rows = _held("seq, stream, event_id, fields, id, at")
    minted = any(row[4] != _derived(row[2]) for row in rows)
    op.create_table(
        "event_outbox",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("stream", sa.String(), nullable=False),
        sa.Column("event_id", sa.String(), nullable=False, unique=True),
        sa.Column("fields", sa.JSON(), nullable=False),
        sa.Column("at", sa.Float(), nullable=True),
        *([sa.Column("uuid", sa.String(), nullable=True)] if minted else []),
        sqlite_autoincrement=True,
    )
    insert = sa.text(
        "INSERT INTO event_outbox (id, stream, event_id, fields, at, uuid) VALUES (:id, :s, :e, :f, :at, :u)"
        if minted
        else "INSERT INTO event_outbox (id, stream, event_id, fields, at) VALUES (:id, :s, :e, :f, :at)"
    )
    for seq, stream, event_id, fields, old, at in rows:
        op.get_bind().execute(insert, {"id": seq, "s": stream, "e": event_id, "f": fields, "at": at, "u": old})
    op.drop_table("event_outbox_old")
    if (
        mark := op.get_bind()
        .execute(sa.text("SELECT cast(value AS INTEGER) FROM settings WHERE key = :k"), {"k": _MARK})
        .scalar()
    ):
        sequence = sa.text("UPDATE sqlite_sequence SET seq = max(seq, :m) WHERE name = 'event_outbox'")
        if not op.get_bind().execute(sequence, {"m": mark}).rowcount:
            op.get_bind().execute(
                sa.text("INSERT INTO sqlite_sequence (name, seq) VALUES ('event_outbox', :m)"), {"m": mark}
            )
    op.get_bind().execute(sa.text("DELETE FROM settings WHERE key = :k"), {"k": _MARK})
