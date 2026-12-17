"""The task rows the native board serves its reads and writes from: a task's row, the alias a task answers to, and the
dependency graph. A task is held nowhere else: no file of it is written (D2)."""

import threading
from collections.abc import Collection, Generator, Mapping
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any

from sqlalchemy import Engine

from starpulse.event_log.pinned import connected, writing
from starpulse.event_log.readmodel import rows
from starpulse.event_log.readmodel.fold import Row

if TYPE_CHECKING:
    from starpulse.event_log.readmodel.read_model import ReadModel

#: How many replayed rows are kept, the least recently read dropped first.
_KEPT = 2048
#: A `since` no task changed at or after, so `open` leaves out every Done task.
_FOREVER = 1e18


class TaskView:
    """Reads each task's stored row and keeps it until another write moves its version; a reader sees the row at the
    version it read."""

    def __init__(self) -> None:
        self._engine: Engine | None = None
        self._model: ReadModel | None = None
        self._rows: dict[str, Row] = {}
        self._aliases: dict[str, str] = {}
        self._lock = threading.Lock()
        #: The rows this thread's `reading` holds, by the name asked for.
        self._block = threading.local()

    def attach(self, engine: Engine) -> None:
        # Imported here: `ReadModel` loads the adapter models, which a board that never attaches must not pay for.
        from starpulse.event_log.readmodel.read_model import ReadModel

        self._engine, self._model = engine, ReadModel(engine)
        self.listed()

    def listed(self) -> list[tuple[str, list[str]]]:
        """Each task that lists an alias with its aliases, as the History names them now."""
        if self._model is None:
            return []
        found: dict[str, list[str]] = {}
        for alias, task in self._model.aliased().items():
            found.setdefault(task, []).append(alias)
        with self._lock:
            self._aliases = {alias.casefold(): task for task, aliases in found.items() for alias in aliases}
        return list(found.items())

    def open(self, done: str | None) -> list[dict[str, Any]]:
        """The unarchived tasks not in the `done` lane, as the read model has folded them: each one's id, milestone, labels,
        dependencies and references."""
        return [] if self._model is None else self._model.snapshot(done or "", _FOREVER)

    def open_values(self, done: str | None, column: str) -> list[tuple[str, Any]]:
        """The open tasks' ids, each with its `column` of `open` alone: a rule that looks across them reads no other."""
        return [] if self._model is None else self._model.live_values(done or "", _FOREVER, column)

    def open_dependents(self, done: str | None, ids: Collection[str]) -> list[str]:
        """The ids of the open tasks that list any of the tasks `ids` name as a dependency, in id order."""
        return [] if self._model is None else self._model.dependents(done or "", _FOREVER, ids)

    def holding(self, done: str | None, milestone: Collection[str]) -> list[str] | None:
        """The ids of the open tasks whose milestone is one of the names in `milestone`, in any case; None before the view
        is attached, when no task can be read."""
        if self._model is None:
            return None
        wanted = {name.casefold() for name in milestone if name}
        return [item["id"] for item in self.open(done) if str(item.get("milestone") or "").casefold() in wanted]

    def finished(self, done: str | None) -> list[str]:
        """The ids of the unarchived tasks in the `done` lane, of any age, as the read model has folded them."""
        return [] if self._model is None or not done else self._model.held_done(done)

    def allocate(self, prefix: str) -> int:
        """The N a new `<prefix>-N` takes: the prefix's counter raised by one, in a write transaction of its own, or in the
        open write's savepoint, whose raise takes the number back with the task that drew it: none is issued twice, for a
        number taken back named no task. 1 before the view is attached."""
        engine = self._engine
        if engine is None:
            return 1
        with writing(engine) as db:
            return rows.next_number(db, prefix)

    def dependencies_of(self, ids: Collection[str]) -> dict[str, list[str]]:
        return self._model.dependencies_of(ids) if self._model is not None else {}

    def row(self, task: str) -> Row | None:
        """`task`'s row at its current version, found by its id, then an alias, then its id in any case; None for a task
        with no row. The row is shared: a reader copies what it keeps."""
        if (row := getattr(self._block, "rows", {}).get(task)) is not None:
            return row
        engine = self._engine
        if engine is None or (key := self._key(task)) is None:
            return None
        with self._lock:
            held = self._rows.get(key)
        with connected(engine) as db:  # the row's version, and the row itself only when another write moved it
            if held is not None and (found := rows.head(db, key)) is not None and found[1] == held["version"]:
                return held
            stored = rows.load_at(db, key)[0]
        return None if stored is None else self._remembered(key, stored)

    def place(self, task: str) -> Mapping[str, Any] | None:
        """`task`'s archived flag, lane and milestone as stored now, found as `row` finds it, with none of the rest."""
        engine = self._engine
        if engine is None or (key := self._key(task)) is None:
            return None
        with connected(engine) as db:
            return rows.place(db, key)

    @contextmanager
    def reading(self, tasks: Collection[str]) -> Generator[None]:
        """Within the block this thread's `row` answers each of `tasks` stored under that name from one read of them all,
        made on entry; any other name is read as `row` reads it."""
        self._block.rows = self._rows_of(tasks) if tasks else {}
        try:
            yield
        finally:
            self._block.rows = {}

    @contextmanager
    def one_row(self, task: str) -> Generator[Row | None]:
        """`task`'s row read now, which this thread's `row` then answers without reading the History again, until a write
        `release`s it or the block ends."""
        self.release()
        row = self.row(task)
        self._block.rows = {} if row is None else {task: row}
        try:
            yield row
        finally:
            self.release()

    def release(self) -> None:
        """Drop the rows this thread holds, so its next `row` reads the History: a write calls it."""
        self._block.rows = {}

    def _rows_of(self, tasks: Collection[str]) -> dict[str, Row]:
        engine = self._engine
        if engine is None:
            return {}
        with self._lock:  # an alias another task answers to is left to `row`, which resolves it
            unread = [task for task in tasks if task.casefold() not in self._aliases]
        with connected(engine) as db:
            stored = rows.load_many(db, unread)
        return {task: self._remembered(task, row) for task, row in stored.items()}

    def _remembered(self, key: str, row: Row) -> Row:
        with self._lock:
            self._rows.pop(key, None)
            self._rows[key] = row
            while len(self._rows) > _KEPT:
                del self._rows[next(iter(self._rows))]
            for alias in row["aliases"]:
                self._aliases[alias.casefold()] = key
        return row

    def _key(self, task: str) -> str | None:
        engine, model = self._engine, self._model
        if engine is None or model is None:
            return None
        with self._lock:
            if task in self._rows:
                return task
            aliased = self._aliases.get(task.casefold())
        with connected(engine) as db:
            if rows.head(db, task) is not None:
                return task
        if aliased:
            return aliased
        found = model.task(task)
        return str(found["id"]) if found else None
