"""The search index's five tables take a UUID primary key `id`, name a task by `task_id`, and keep their natural key unique.

The index is derived, so a row whose task is in neither the tasks nor the retired tasks is dropped, and so is a table of a
shape no release since has written (the FTS5 table, or vectors without sign bits): the fold places those tasks again. A
vector's old integer becomes its `seq`, the position a search reads what changed from. A table the store lacks is left
for `SearchIndex.open` to make, and one it already made in the new shape is left alone."""

import uuid
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from itertools import chain
from typing import Any

import sqlalchemy as sa
from alembic import op

revision: str = "d5e8a3b71f04"
down_revision: str | tuple[str, ...] | None = "8c1f5a7d2e94"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None
renames_or_drops = True

_NEW = {
    "task_search": (
        "id TEXT PRIMARY KEY, task_id TEXT NOT NULL UNIQUE, key TEXT NOT NULL, title TEXT NOT NULL, "
        "description TEXT NOT NULL, criteria TEXT NOT NULL, notes TEXT NOT NULL, comments TEXT NOT NULL, "
        "lane TEXT NOT NULL, digest TEXT NOT NULL, title_key TEXT NOT NULL"
    ),
    "task_vectors": (
        "id TEXT PRIMARY KEY, seq INTEGER NOT NULL UNIQUE, task_id TEXT NOT NULL, model TEXT NOT NULL, "
        "piece INTEGER NOT NULL, field TEXT NOT NULL, start INTEGER NOT NULL, stop INTEGER NOT NULL, "
        "hash TEXT NOT NULL, bits BLOB NOT NULL, UNIQUE (task_id, model, piece)"
    ),
    "task_vector_values": (
        "id TEXT PRIMARY KEY, task_vector_id TEXT NOT NULL UNIQUE REFERENCES task_vectors (id) ON DELETE CASCADE, "
        "vector BLOB NOT NULL"
    ),
    "task_facets": "id TEXT PRIMARY KEY, task_id TEXT NOT NULL UNIQUE, labels TEXT NOT NULL, finished_at REAL",
    "task_pending": "id TEXT PRIMARY KEY, task_id TEXT NOT NULL UNIQUE",
}
_NEW_INDEXES = {
    "task_search": (
        "CREATE INDEX task_search_titles ON task_search (title_key)",
        "CREATE INDEX task_search_keys ON task_search (key)",
    ),
    "task_vectors": ("CREATE INDEX task_vectors_firsts ON task_vectors (model, task_id) WHERE piece = 0",),
}
#: What each table's rows copy, in the order of the new table's columns.
_UP = {
    "task_search": (
        "INSERT INTO task_search SELECT starpulse_uuid5('task_search', o.task_row), m.task_id, o.task, o.title, "
        "o.description, o.criteria, o.notes, o.comments, o.lane, o.digest, o.title_key "
        "FROM task_search_old o JOIN search_task m USING (task_row)"
    ),
    "task_vectors": (
        "INSERT INTO task_vectors SELECT starpulse_uuid5('task_vectors', o.id), o.id, m.task_id, o.model, o.piece, "
        "o.field, o.start, o.stop, o.hash, o.bits FROM task_vectors_old o JOIN search_task m USING (task_row)"
    ),
    "task_vector_values": (
        "INSERT INTO task_vector_values SELECT starpulse_uuid5('task_vector_values', o.id), v.id, o.vector "
        "FROM task_vector_values_old o JOIN task_vectors v ON v.seq = o.id"
    ),
    "task_facets": (
        "INSERT INTO task_facets SELECT starpulse_uuid5('task_facets', o.task_row), m.task_id, o.labels, "
        "o.finished_at FROM task_facets_old o JOIN search_task m USING (task_row)"
    ),
    "task_pending": (
        "INSERT INTO task_pending SELECT starpulse_uuid5('task_pending', o.task_row), m.task_id "
        "FROM task_pending_old o JOIN search_task m USING (task_row)"
    ),
}


def _derived(*key: object) -> str:
    """The UUIDv5 of a table name and a row's old primary key, formatted here: SQL's `||` rounds a REAL."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, ":".join(map(str, key))))


@contextmanager
def _rewrite() -> Generator[None]:
    """`starpulse_uuid5` in SQL, and a 256 MiB page cache: on the default one the random ids thrash their indexes."""
    bind = op.get_bind()
    sqlite: Any = bind.connection.dbapi_connection
    sqlite.create_function("starpulse_uuid5", -1, _derived, deterministic=True)
    cache = bind.exec_driver_sql("PRAGMA cache_size").scalar_one()
    bind.exec_driver_sql("PRAGMA cache_size = -262144")
    try:
        yield
    finally:
        bind.exec_driver_sql(f"PRAGMA cache_size = {int(cache)}")


def _held(bind: sa.Connection) -> dict[str, set[str]]:
    """Each of the index's tables the store holds, with its columns; the virtual table of the first release has none."""
    return {
        table: {column["name"] for column in sa.inspect(bind).get_columns(table)}
        for table in _NEW
        if sa.inspect(bind).has_table(table)
    }


def _rebuild(bind: sa.Connection, tables: list[str]) -> None:
    """Make each of `tables` the store holds again in the new shape, with its rows and indexes."""
    held = [table for table in tables if table in _held(bind)]
    for index in chain.from_iterable(_NEW_INDEXES.get(table, ()) for table in held):
        bind.exec_driver_sql(f"DROP INDEX IF EXISTS {index.split()[2]}")
    for table in held:
        bind.exec_driver_sql(f"ALTER TABLE {table} RENAME TO {table}_old")
    for table in held:
        bind.exec_driver_sql(f"CREATE TABLE {table} ({_NEW[table]})")
        for index in _NEW_INDEXES.get(table, ()):
            bind.exec_driver_sql(index)
    for table in held:
        bind.exec_driver_sql(_UP[table])
    # The values first: their foreign key runs to the vectors.
    for table in reversed(held):
        bind.exec_driver_sql(f"DROP TABLE {table}_old")


def _made(bind: sa.Connection) -> set[str]:
    """The tables `SearchIndex.open` already made in the new shape, which a store opened before its migration holds."""
    return {table for table, columns in _held(bind).items() if columns & {"task_id", "task_vector_id"}}


def _unfit(bind: sa.Connection) -> list[str]:
    """The tables no copy can carry: the virtual one, and vectors without sign bits with the values that follow them."""
    held = _held(bind)
    virtual = bind.exec_driver_sql(
        "SELECT 1 FROM sqlite_master WHERE name = 'task_search' AND sql LIKE 'CREATE VIRTUAL%'"
    )
    unfit = ["task_search"] if virtual.first() else []
    if "bits" not in held.get("task_vectors", {"bits"}) or "task_vectors" not in held:
        unfit += ["task_vectors", "task_vector_values"]
    return unfit


def upgrade() -> None:
    bind = op.get_bind()
    with _rewrite():
        for table in _unfit(bind):
            bind.exec_driver_sql(f"DROP TABLE IF EXISTS {table}")
        made = _made(bind)
        # Each old row number with the id of the live or retired task whose key the old search row names, or of the live
        # task whose own id it names, a row placed before its task was keyed, which a row under the key outranks.
        bind.exec_driver_sql("CREATE TEMP TABLE search_task (task_row INTEGER PRIMARY KEY, task_id TEXT NOT NULL)")
        if "task_search" in _held(bind) and "task_search" not in made:
            for owners, named in (("tasks", "key"), ("retired_tasks", "key"), ("tasks", "id")):
                bind.exec_driver_sql(
                    "INSERT OR IGNORE INTO search_task SELECT s.task_row, t.id FROM task_search s "  # noqa: S608
                    f"JOIN {owners} t ON t.{named} = s.task WHERE t.id NOT IN (SELECT task_id FROM search_task)"
                )
        _rebuild(bind, [table for table in _NEW if table not in made])
        bind.exec_driver_sql("DROP TABLE search_task")


def downgrade() -> None:
    """The index is derived: the release before makes its tables again and the fold places each task."""
    for table in reversed(_NEW):
        op.execute(f"DROP TABLE IF EXISTS {table}")
