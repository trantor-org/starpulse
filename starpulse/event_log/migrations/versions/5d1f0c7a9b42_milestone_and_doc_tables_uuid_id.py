"""Milestones and the doc index take a UUID primary key `id`, each natural key kept in `key` or `path`; a task and a retired
task name their milestone by that id in `milestone_id`.

A milestone keeps the `uuid` it has as its id, a doc the UUID its `names` holds; a row with none takes the UUIDv5 of the
table and its old key. A task naming no milestone holds null, and one naming a key no milestone has keeps that text.

Revision ID: 5d1f0c7a9b42
Revises: 5f1c0a9d7e3b
"""

import re
import uuid
from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op

revision: str = "5d1f0c7a9b42"
down_revision: str | None = "5f1c0a9d7e3b"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None
renames_or_drops = True

_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
#: The indexes on a task's milestone column: each one's name and table, its columns, and the rows it holds.
_INDEXES = (
    ("ix_tasks_live_milestone", "tasks", "{}", " WHERE archived = 0"),
    ("ix_tasks_archived_milestone", "tasks", '{}, updated_at DESC, "key"', " WHERE archived = 1"),
    ("ix_retired_tasks_milestone", "retired_tasks", '{}, "key"', ""),
)


def _derived(table: str, key: object) -> str:
    """The id a row written without one takes: the UUIDv5 of the table name and its old primary key."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"{table}:{key}"))


def _claim(taken: set[str], proposed: str | None, table: str, key: object) -> str:
    found = proposed if proposed and proposed not in taken else _derived(table, key)
    taken.add(found)
    return found


def _doc_uuid(names: str | None) -> str | None:
    """The UUID a doc's `names` holds: the front matter's own, beside the ids it once had."""
    return next((token for token in (names or "").split() if _UUID.fullmatch(token)), None)


def _read(table: str) -> list[dict]:
    """The stored values as the driver holds them, so a JSON document is written back byte for byte."""
    return [dict(row) for row in op.get_bind().execute(sa.text(f"SELECT * FROM {table}")).mappings()]


def _replace(table: str, rows: list[dict], columns: list[sa.Column]) -> None:
    op.drop_table(table)
    op.create_table(table, *columns)
    if rows:
        names, values = ", ".join(f'"{name}"' for name in rows[0]), ", ".join(f":{name}" for name in rows[0])
        op.get_bind().execute(sa.text(f"INSERT INTO {table} ({names}) VALUES ({values})"), rows)


def _column(name: str, kind: type, **kwargs: Any) -> sa.Column:
    kwargs.setdefault("nullable", False)
    return sa.Column(name, kind(), **kwargs)


def _milestone_columns(*, keyed: bool) -> list[sa.Column]:
    """`keyed`: `id` is the UUID and `key` the `m-N`; else `id` is the `m-N` and `uuid` the UUID."""
    return [
        _column("id", sa.String, primary_key=True),
        _column("key" if keyed else "uuid", sa.String, unique=keyed),
        _column("title", sa.String),
        _column("outcome", sa.Text, server_default=""),
        _column("description", sa.Text, server_default=""),
        _column("retro", sa.Text, server_default=""),
        _column("specs", sa.JSON),
        _column("adrs", sa.JSON),
        _column("archived", sa.Boolean, server_default=sa.text("0")),
        _column("at", sa.Float),
        _column("event_id", sa.String),
    ]


def _doc_columns(*, keyed: bool, kept: bool = False) -> list[sa.Column]:
    return [
        *([_column("id", sa.String, primary_key=True)] if keyed else []),
        _column("path", sa.String, primary_key=not keyed, unique=keyed),
        _column("key" if keyed else "id", sa.String),
        _column("title", sa.String),
        _column("type", sa.String),
        _column("names", sa.String, nullable=True),
        *([_column("uuid", sa.String, nullable=True)] if kept else []),
    ]


def _index_milestones(column: str) -> None:
    for name, table, columns, where in _INDEXES:
        op.execute(f"CREATE INDEX {name} ON {table} ({columns.format(column)}){where}")


def _drop_milestone_indexes() -> None:
    for name, *_ in _INDEXES:
        op.drop_index(name)


def upgrade() -> None:
    taken: set[str] = set()
    milestones = [
        {"id": _claim(taken, row["uuid"], "milestones", row["id"]), "key": row["id"]}
        | {name: value for name, value in row.items() if name not in ("id", "uuid")}
        for row in _read("milestones")
    ]
    _replace("milestones", milestones, _milestone_columns(keyed=True))
    taken = set()
    docs = [
        {"id": _claim(taken, row.get("uuid") or _doc_uuid(row["names"]), "doc_index", row["path"]), "key": row["id"]}
        | {name: value for name, value in row.items() if name not in ("id", "uuid")}
        for row in _read("doc_index")
    ]
    _replace("doc_index", docs, _doc_columns(keyed=True))
    op.create_index("ix_doc_index_key", "doc_index", ["key"])
    _drop_milestone_indexes()
    for table in ("tasks", "retired_tasks"):
        named = f"coalesce((SELECT id FROM milestones WHERE key = {table}.milestone), {table}.milestone)"
        op.execute(f"ALTER TABLE {table} ADD COLUMN milestone_id VARCHAR")
        op.execute(f"UPDATE {table} SET milestone_id = {named}")
        op.execute(f"ALTER TABLE {table} DROP COLUMN milestone")
    op.execute("UPDATE tasks SET milestone_id = NULL WHERE milestone_id = ''")
    _index_milestones("milestone_id")


def downgrade() -> None:
    """A doc's id this release minted cannot be read from its names again, so the table then keeps its ids in a nullable
    column."""
    _drop_milestone_indexes()
    keyed = "(SELECT key FROM milestones WHERE id = {}.milestone_id)"
    op.execute("ALTER TABLE retired_tasks ADD COLUMN milestone VARCHAR")
    op.execute(f"UPDATE retired_tasks SET milestone = coalesce({keyed.format('retired_tasks')}, milestone_id)")
    op.execute("ALTER TABLE retired_tasks DROP COLUMN milestone_id")
    op.execute("ALTER TABLE tasks ADD COLUMN milestone VARCHAR NOT NULL DEFAULT ''")
    op.execute(f"UPDATE tasks SET milestone = coalesce({keyed.format('tasks')}, milestone_id, '')")
    _batch_drop_milestone_id()
    _index_milestones("milestone")
    rows = _read("doc_index")
    minted = any(row["id"] not in (_derived("doc_index", row["path"]), _doc_uuid(row["names"])) for row in rows)
    docs = [
        {"path": row["path"], "id": row["key"]}
        | {name: row[name] for name in ("title", "type", "names")}
        | ({"uuid": row["id"]} if minted else {})
        for row in rows
    ]
    _replace("doc_index", docs, _doc_columns(keyed=False, kept=minted))
    op.create_index("ix_doc_index_id", "doc_index", ["id"])
    milestones = [
        {"id": row["key"], "uuid": row["id"]}
        | {name: value for name, value in row.items() if name not in ("id", "key")}
        for row in _read("milestones")
    ]
    _replace("milestones", milestones, _milestone_columns(keyed=False))


def _batch_drop_milestone_id() -> None:
    """Drop `tasks.milestone_id` and the default `milestone` took to be added, which SQLite lets only a rebuild do; the
    table's other indexes are dropped and made again around it."""
    db = op.get_bind()
    kept = db.execute(
        sa.text("SELECT name, sql FROM sqlite_master WHERE type = 'index' AND tbl_name = 'tasks' AND sql IS NOT NULL")
    ).all()
    for name, _ in kept:
        op.drop_index(name)
    with op.batch_alter_table("tasks", recreate="always") as batch:
        batch.drop_column("milestone_id")
        batch.alter_column("milestone", existing_type=sa.String(), existing_nullable=False, server_default=None)
    for _, ddl in kept:
        op.execute(ddl)
