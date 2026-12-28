"""The owner's kinds, each kind's path of phases, and types: read them, or apply a list whole.

The Board's Rust rules make each apply, since an open task is the Board's: in the store's writer, or here when none
holds the store.
"""

from collections.abc import Callable, Sequence
from typing import Any

import _starpulse_board
from sqlalchemy import Connection, Engine, Table, select

from starpulse.event_log.schema.tables import task_kind_paths, task_kinds, task_types


class NameInUse(ValueError):
    """A list that drops a key an open task names."""


class TaskLists:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def kinds(self) -> tuple[list[dict[str, Any]], int]:
        """The listed kinds in their order, then the dropped ones, each with its path, and the list's version."""
        with self._engine.connect() as db:
            db.exec_driver_sql("BEGIN")  # one snapshot for both reads: sqlite3 sends none before a SELECT
            items, version = _read(db, task_kinds)
            paths: dict[str, list[str]] = {}
            steps = select(task_kind_paths.c.kind_id, task_kind_paths.c.phase).order_by(task_kind_paths.c.position)
            for kind, phase in db.execute(steps):
                paths.setdefault(kind, []).append(phase)
        return [item | {"path": paths.get(item.pop("id"), [])} for item in items], version

    def types(self) -> tuple[list[dict[str, Any]], int]:
        """The listed types in their order, then the dropped ones, and the list's version."""
        with self._engine.connect() as db:
            items, version = _read(db, task_types)
        for item in items:
            del item["id"]
        return items, version

    def keys(self, field: str) -> list[str]:
        """The keys the list of the task field `field` (`kind` or `type`) takes, in its order: none it dropped."""
        table = task_kinds if field == "kind" else task_types
        query = select(table.c.key).where(~table.c.retired).order_by(table.c.position, table.c.key)
        with self._engine.connect() as db:
            return list(db.execute(query).scalars())

    def put_kinds(self, items: Sequence[dict[str, Any]]) -> None:
        """Make `items` the kind list; `NameInUse` when an open task names a kind it drops."""
        from starpulse.event_log.writer.writes import PutTaskKinds  # noqa: PLC0415 -- loading a board loads no pydantic

        self._saved(PutTaskKinds(items=list(items)), _starpulse_board.put_task_kinds)

    def put_types(self, items: Sequence[dict[str, str]]) -> None:
        """Make `items` the type list; `NameInUse` when an open task names a type it drops."""
        from starpulse.event_log.writer.writes import PutTaskTypes  # noqa: PLC0415 -- loading a board loads no pydantic

        self._saved(PutTaskTypes(items=list(items)), _starpulse_board.put_task_types)

    def _saved(self, write: Any, rules: Callable[[Connection, str], str]) -> None:
        from starpulse.event_log.writer import client  # noqa: PLC0415 -- loading a board loads no pydantic

        try:
            if client.send(self._engine.url.database, write) is None:
                # the rules' first write takes the write lock, so two applies cannot take one version
                with self._engine.begin() as db:
                    rules(db, write.model_dump_json())
        except client.WriteInvalid as refusal:
            raise NameInUse(str(refusal)) from refusal
        except _starpulse_board.Refused as refusal:
            raise NameInUse(refusal.args[1]) from refusal


def _read(db: Connection, table: Table) -> tuple[list[dict[str, Any]], int]:
    columns = (table.c.id, table.c.key, table.c.label, table.c.retired, table.c.version)
    rows = db.execute(select(*columns).order_by(table.c.retired, table.c.position, table.c.key)).mappings().all()
    items = [{name: row[name] for name in ("id", "key", "label", "retired")} for row in rows]
    return items, max((row["version"] for row in rows), default=0)
