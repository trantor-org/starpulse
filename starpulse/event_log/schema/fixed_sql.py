"""Hot reads as fixed SQL, run by `Connection.exec_driver_sql`.

SQLAlchemy builds and compiles a statement on its first execute, which a cold worker's first request pays (3 to 4 ms a
statement); the same text run by the driver pays neither. A caller keeps its Table definitions: the SQL spells each
column out and `decode` restores the values a Table's types would, so a row reads as the SQLAlchemy statement's row.
"""

import json
import sys
from collections.abc import Callable, Mapping
from functools import cache
from typing import Any

from sqlalchemy import JSON, Boolean, Table

from starpulse.event_log.schema.tables import UtcDateTime, from_stored


def columns(table: Table, *without: str) -> str:
    """`table`'s columns quoted for a SELECT list under their column keys, in table order, less those in `without`."""
    return ", ".join(f'"{column.name}" AS "{column.key}"' for column in table.c if column.name not in without)


def loads(value: Any) -> Any:
    """A JSON column's value as the driver returns it: its text loaded; a number, which SQLite's numeric affinity stores
    as a number, as it is."""
    return json.loads(value) if isinstance(value, str) else value


@cache
def _decoders(table: Table) -> dict[str, Callable[[Any], Any]]:
    return {
        column.key: loads
        if isinstance(column.type, JSON)
        else from_stored
        if isinstance(column.type, UtcDateTime)
        else bool
        for column in table.c
        if isinstance(column.type, JSON | Boolean | UtcDateTime)
    }


def decode(table: Table, row: Mapping[str, Any]) -> dict[str, Any]:
    """`row` as the SQLAlchemy statement over `table` returns it: the JSON text of a JSON column loaded, the integer of a
    Boolean one a bool, the text of a `UtcDateTime` one an aware datetime, and a null left null."""
    decoders = _decoders(table)
    # The driver builds the column names anew for each statement run: interned, the rows a reader keeps share one copy.
    return {
        sys.intern(str(key)): value if value is None or key not in decoders else decoders[key](value)
        for key, value in row.items()
    }
