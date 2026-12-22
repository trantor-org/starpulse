"""The last seven tables keyed by a name or an integer take a UUID primary key `id`, their old key kept unique.

The two one-row tables keep their one row by `slot`, the old integer `id`, unique and held to 1. A row's `id` is the
UUIDv5 of its table and old key. Each table is made again from its own stored DDL, so no column or check is restated.

The release before this one reads the one-row tables by `id` and writes no `id`, so the revision is marked. An id a
downgrade could not derive again is kept in a nullable column.

Revision ID: c41d7e9a2b56
Revises: d3a8f1c6b2e9
"""

import re
import uuid
from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op

revision: str = "c41d7e9a2b56"
down_revision: str | tuple[str, ...] | None = "d3a8f1c6b2e9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None
renames_or_drops = True

#: Each table and its natural key. A one-row table's old key is the integer `id`, which becomes `slot`.
_KEYED = {
    "adapter_config": "name",
    "github_pulls": "pull_request_id",
    "harness_config": "harness",
    "machine_geometry": "level",
    "task_counters": "prefix",
}
_ONE_ROW = ("scheduler_settings", "ui_preferences")


def _derived(table: str, key: object) -> str:
    """The id a row written without one takes: the UUIDv5 of the table name and its old primary key."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"{table}:{key}"))


def _cut(pattern: str, replacement: str, ddl: str, table: str) -> str:
    ddl, cut = re.subn(pattern, replacement, ddl, count=1)
    assert cut == 1, f"{table} is not declared as this revision expects"
    return ddl


def _stored(table: str) -> tuple[str, list[dict[str, Any]]]:
    """The DDL of `table` and its rows in the order stored, each value as the driver holds it."""
    bind = op.get_bind()
    ddl = bind.execute(
        sa.text("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = :table"), {"table": table}
    ).scalar_one()
    return ddl, [dict(row) for row in bind.execute(sa.text(f"SELECT * FROM {table} ORDER BY rowid")).mappings()]


def _replace(table: str, ddl: str, rows: list[dict[str, Any]]) -> None:
    op.execute(sa.text(_cut(rf'^CREATE TABLE "?{table}"?', f'CREATE TABLE "{table}__rebuilt"', ddl, table)))
    if rows:
        names, values = ", ".join(f'"{name}"' for name in rows[0]), ", ".join(f":{name}" for name in rows[0])
        op.get_bind().execute(sa.text(f'INSERT INTO "{table}__rebuilt" ({names}) VALUES ({values})'), rows)
    op.execute(sa.text(f"DROP TABLE {table}"))
    op.execute(sa.text(f'ALTER TABLE "{table}__rebuilt" RENAME TO {table}'))


def upgrade() -> None:
    for table in (*_KEYED, *_ONE_ROW):
        one_row = table in _ONE_ROW
        key, kept = ("slot", "uuid") if one_row else (_KEYED[table], "id")
        ddl, rows = _stored(table)
        ddl = re.sub(rf"\b{kept} VARCHAR,\s*", "", ddl, count=1)  # the column a downgrade kept
        if one_row:
            ddl = _cut(r"\bid INTEGER NOT NULL", "slot INTEGER NOT NULL", ddl, table)
            ddl = _cut(r"CHECK \(id = 1\)", "CHECK (slot = 1)", ddl, table)
        old = "id" if one_row else key
        ddl = _cut(rf"PRIMARY KEY \({old}\)", f"PRIMARY KEY (id), \n\tUNIQUE ({key})", ddl, table)
        ddl = _cut(r"\(", "(\n\tid VARCHAR NOT NULL, ", ddl, table)
        for row in rows:
            value = row.pop("id") if one_row else row[key]
            if one_row:
                row["slot"] = value
            row["id"] = row.pop(kept, None) or _derived(table, value)
        _replace(table, ddl, rows)


def downgrade() -> None:
    """An id this release minted cannot be derived again, so a table holding one keeps its ids in a nullable column."""
    for table in (*_KEYED, *_ONE_ROW):
        one_row = table in _ONE_ROW
        key, kept = ("slot", "uuid") if one_row else (_KEYED[table], "id")
        ddl, rows = _stored(table)
        minted = any(row["id"] != _derived(table, row[key]) for row in rows)
        ddl = _cut(r"\bid VARCHAR NOT NULL,\s*", "", ddl, table)
        old = "id" if one_row else key
        ddl = _cut(rf"PRIMARY KEY \(id\),\s*UNIQUE \({key}\)", f"PRIMARY KEY ({old})", ddl, table)
        if one_row:
            ddl = _cut(r"\bslot INTEGER NOT NULL", "id INTEGER NOT NULL", ddl, table)
            ddl = _cut(r"CHECK \(slot = 1\)", "CHECK (id = 1)", ddl, table)
        if minted:
            ddl = _cut(r"\(", f"(\n\t{kept} VARCHAR, ", ddl, table)
        for row in rows:
            row_id = row.pop("id")
            if one_row:
                row["id"] = row.pop("slot")
            if minted:
                row[kept] = row_id
        _replace(table, ddl, rows)
