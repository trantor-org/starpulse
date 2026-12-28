"""The enabled adapters' settings as `config.load` reads them: `serve` loads its config before its first child starts, so
a SQLite store is read with the standard library alone and the database stack stays unimported."""

import json
import sqlite3
from contextlib import closing
from typing import Any
from urllib.parse import quote

from starpulse.event_log.database.location import sqlite_file

__all__ = ["enabled"]

_SQLITE = "sqlite:///"
_QUERY = "SELECT name, settings FROM adapter_config WHERE enabled"


def enabled(url: str) -> dict[str, dict[str, Any]]:
    """The settings of each enabled adapter in the store at `url`; none while the store or its table does not exist yet.
    It only reads: a store that is not there is not created."""
    if not url.startswith(_SQLITE):
        return _from_server(url)
    path = sqlite_file(url)
    if not path.is_file():
        return {}
    try:
        with closing(sqlite3.connect(f"file:{quote(str(path))}?mode=ro", uri=True)) as db:
            held = db.execute(_QUERY).fetchall()
    except sqlite3.OperationalError as unread:
        if "no such table" not in str(unread):
            raise  # a locked or unreadable store is a fault to report, not an absence
        return {}
    return {name: json.loads(settings) for name, settings in held}


def _from_server(url: str) -> dict[str, dict[str, Any]]:
    from sqlalchemy import inspect, text

    from starpulse.event_log.log.event_log import store_engine

    engine = store_engine(url)
    try:
        if not inspect(engine).has_table("adapter_config"):
            return {}
        with engine.connect() as db:
            return {name: json.loads(settings) for name, settings in db.execute(text(_QUERY))}
    finally:
        engine.dispose()
