"""A store's schema: its tables, their columns and keys, read without writing to it."""

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

__all__ = ["store_tables"]


def _columns(db: sqlite3.Connection, table: str) -> list[dict[str, Any]]:
    unique = set()
    for index in db.execute(
        "select name from pragma_index_list(?) where [unique] and not partial", (table,)
    ).fetchall():
        indexed = db.execute("select name from pragma_index_info(?)", index).fetchall()
        if len(indexed) == 1:
            unique.add(indexed[0][0])
    return [
        {"name": name, "type": kind or "", "pk": bool(pk), "notnull": bool(notnull), "unique": name in unique}
        for name, kind, pk, notnull in db.execute(
            'select name, type, pk, "notnull" from pragma_table_info(?)', (table,)
        )
    ]


def store_tables(database: Path, *, keep_alembic: bool = False) -> list[dict[str, Any]]:
    """Each table of the SQLite store at `database`, by name, as `{name, columns, fks}`.

    A column is `{name, type, pk, notnull, unique}` and a foreign key `{id, column, table, to}`, where `id` groups the
    columns of one key. Full-text tables are left out, and `alembic_version` unless `keep_alembic`.
    """
    with closing(sqlite3.connect(f"file:{database}?mode=ro", uri=True)) as db:
        names = db.execute(
            "select name from sqlite_master where type = 'table' and name not like 'sqlite_%'"
            " and instr(name, '_fts') = 0 and (? or name != 'alembic_version') order by name",
            (keep_alembic,),
        ).fetchall()
        return [
            {
                "name": name,
                "columns": _columns(db, name),
                "fks": [
                    {"id": key, "column": column, "table": target, "to": referred}
                    for key, target, column, referred in db.execute(
                        'select id, "table", "from", "to" from pragma_foreign_key_list(?)', (name,)
                    )
                ],
            }
            for (name,) in names
        ]
