"""`machine_events` takes a UUID primary key `id`, keeps its integer position as `seq`, and names its task by `task_id`.

A row's `id` is the UUIDv5 of `machine_events:` and its old integer, so a rerun derives the same ids; its `event_id` stays
unique beside it. A downgrade restores the integer as `id` from `seq`, which the rows keep in order. An id this release
minted cannot be derived again, so a downgrade of a table holding one keeps its ids in a nullable column `uuid`, which the
next upgrade reads back.

Revision ID: e6b3a9d1c752
Revises: d7b3e9a1c5f2
"""

import uuid
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from typing import Any

import sqlalchemy as sa
from alembic import op

revision: str = "e6b3a9d1c752"
down_revision: str | tuple[str, ...] | None = "d7b3e9a1c5f2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None
renames_or_drops = True

#: The columns the rebuild copies as they are.
_KEPT = ("event_id", "run", "machine", "event", "actor", "occurred_at", "sha", "state", "machine_version")
_INDEXES = (("run", ("run", "machine", "occurred_at")), ("machine", ("machine", "occurred_at")))


def _derived(token: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, token))


@contextmanager
def _rewrite() -> Generator[None]:
    """`starpulse_uuid5` in SQL, and a 256 MiB page cache: on the default one the random ids thrash their indexes."""
    bind = op.get_bind()
    sqlite: Any = bind.connection.dbapi_connection
    sqlite.create_function("starpulse_uuid5", 1, _derived, deterministic=True)
    cache = bind.exec_driver_sql("PRAGMA cache_size").scalar_one()
    bind.exec_driver_sql("PRAGMA cache_size = -262144")
    try:
        yield
    finally:
        bind.exec_driver_sql(f"PRAGMA cache_size = {int(cache)}")


def _rebuild(upgraded: bool) -> None:
    """Rebuild the table in the shape `upgraded` names, from the other, and recreate its indexes."""
    bind = op.get_bind()
    held = {column["name"] for column in sa.inspect(bind).get_columns("machine_events")}
    derived = "starpulse_uuid5('machine_events:' || {})"
    minted = (
        not upgraded
        and bind.exec_driver_sql(
            f"SELECT EXISTS (SELECT 1 FROM machine_events WHERE id != {derived.format('seq')})"  # noqa: S608
        ).scalar_one()
    )
    task = ("task_uuid", "task_id") if upgraded else ("task_id", "task_uuid")
    for index in (f"ix_machine_events_{task[0]}", *(f"ix_machine_events_{name}" for name, _ in _INDEXES)):
        op.drop_index(index, table_name="machine_events")
    op.rename_table("machine_events", "machine_events_old")
    if upgraded:
        head = [sa.Column("id", sa.String(), nullable=False), sa.Column("seq", sa.Integer(), nullable=False)]
        keys = [sa.PrimaryKeyConstraint("id"), sa.UniqueConstraint("seq")]
    else:
        head = [sa.Column("id", sa.Integer(), nullable=False)]
        keys = [sa.PrimaryKeyConstraint("id")]
    op.create_table(
        "machine_events",
        *head,
        sa.Column("event_id", sa.String(), nullable=False),
        sa.Column("run", sa.String()),
        sa.Column("machine", sa.String(), nullable=False),
        sa.Column("event", sa.String(), nullable=False),
        sa.Column("actor", sa.String()),
        sa.Column("occurred_at", sa.Float(), nullable=False),
        sa.Column("sha", sa.String()),
        sa.Column(task[1], sa.String()),
        sa.Column("state", sa.String()),
        sa.Column("machine_version", sa.String()),
        *([sa.Column("uuid", sa.String())] if minted else []),
        *keys,
        sa.UniqueConstraint("event_id"),
    )
    if upgraded:
        key = derived.format("old.id")
        ids = f"coalesce(old.uuid, {key}), old.id" if "uuid" in held else f"{key}, old.id"
    else:
        ids = "old.seq"
    names = ("id, seq" if upgraded else "id", *_KEPT, task[1], *(["uuid"] if minted else []))
    values = (*(f"old.{name}" for name in (*_KEPT, task[0])), *(["old.id"] if minted else []))
    op.execute(
        f"INSERT INTO machine_events ({', '.join(names)}) "  # noqa: S608
        f"SELECT {ids}, {', '.join(values)} FROM machine_events_old AS old"
    )
    op.drop_table("machine_events_old")
    op.create_index(f"ix_machine_events_{task[1]}", "machine_events", [task[1], "machine", "occurred_at"])
    for name, columns in _INDEXES:
        op.create_index(f"ix_machine_events_{name}", "machine_events", list(columns))


def upgrade() -> None:
    # A store stamped back to an earlier revision runs this again on a table it already rebuilt.
    if "seq" in {column["name"] for column in sa.inspect(op.get_bind()).get_columns("machine_events")}:
        return
    with _rewrite():
        _rebuild(upgraded=True)


def downgrade() -> None:
    with _rewrite():
        _rebuild(upgraded=False)
