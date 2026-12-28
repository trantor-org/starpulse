"""The tables StarPulse's table models declare, written as a JSON document with no store open.

`python -m starpulse.event_log.schema.schema_document FILE` writes a list of `{name, columns, fks}`, the shape
`starpulse.event_log.store_tables` reads off a store, and `starpulse tables` prints it.
"""

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from sqlalchemy import PrimaryKeyConstraint, Table, UniqueConstraint
from sqlalchemy.dialects import sqlite

from starpulse.event_log.migrations.compared import METADATA

__all__ = ["main", "write"]


def _unique(table: Table) -> set[str]:
    """The columns that alone are unique, as a primary key, a constraint or a whole-table index."""
    keys = [c.columns for c in table.constraints if isinstance(c, PrimaryKeyConstraint | UniqueConstraint)]
    keys += [i.columns for i in table.indexes if i.unique and i.dialect_options["sqlite"]["where"] is None]
    return {next(iter(columns)).name for columns in keys if len(columns) == 1}


def _table(table: Table) -> dict[str, Any]:
    unique = _unique(table)
    columns = [
        {
            "name": column.name,
            "type": column.type.compile(dialect=sqlite.dialect()),
            "pk": column.primary_key,
            "notnull": not column.nullable,
            "unique": column.name in unique,
        }
        for column in table.columns
    ]
    keys = sorted(table.foreign_key_constraints, key=lambda constraint: list(constraint.column_keys))
    fks = [
        {"id": number, "column": element.parent.name, "table": element.column.table.name, "to": element.column.name}
        for number, constraint in enumerate(keys)
        for element in constraint.elements
    ]
    return {"name": table.name, "columns": columns, "fks": fks}


def _render() -> str:
    declared = [table for metadata in METADATA for table in metadata.tables.values()]
    return json.dumps([_table(table) for table in sorted(declared, key=lambda table: table.name)])


def write(target: Path) -> None:
    """Write the document to `target`."""
    target.write_text(_render())


def main(argv: list[str] | None = None) -> int:
    """`starpulse tables`: print the document."""
    parser = argparse.ArgumentParser(prog="starpulse tables", description="print the tables the table models declare")
    parser.parse_args(argv)
    print(_render())
    return 0


if __name__ == "__main__":
    write(Path(sys.argv[1]))
