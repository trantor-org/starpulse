"""The task History the native board serves its reads and writes from: a task's replayed row, the alias a task answers to,
and the dependency graph. A task is held nowhere else: no file of it is written (D2)."""

import copy
import re
import threading
from collections.abc import Collection, Generator, Sequence
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any

from sqlalchemy import Engine

from starpulse.board.adapters.task_history import KIND
from starpulse.event_log.readmodel import rows
from starpulse.event_log.readmodel.fold import Row, apply
from starpulse.event_log.store import EventStore, StoredEvent
lazy from starpulse.event_log.store.board_tables import TASK_MACHINE
lazy from starpulse.event_log.store.state_rows import engine_index

if TYPE_CHECKING:
    from starpulse.event_log.readmodel.read_model import ReadModel

#: How many replayed rows are kept, the least recently read dropped first.
_KEPT = 2048
#: A `since` no task changed at or after, so `open` leaves out every Done task.
_FOREVER = 1e18


class TaskView:
    """Reads each task's stored row once, then folds only the Events appended since; a reader sees a row at the head it
    read, never a fold's lag. A task with no stored row is replayed from its History."""

    def __init__(self) -> None:
        self._engine: Engine | None = None
        self._store: EventStore | None = None
        self._model: ReadModel | None = None
        self._rows: dict[str, Row] = {}
        self._aliases: dict[str, str] = {}
        #: By prefix, the highest number found and the newest Event id it was read through.
        self._highest: dict[str, tuple[int, int]] = {}
        self._lock = threading.Lock()
        #: The rows this thread's `reading` holds, by the name asked for.
        self._block = threading.local()

    def attach(self, engine: Engine) -> None:
        # Imported here: `ReadModel` loads the adapter models, which a board that never attaches must not pay for.
        from starpulse.event_log.readmodel.read_model import ReadModel

        self._engine, self._store, self._model = engine, EventStore(engine), ReadModel(engine)
        self._highest = {}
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

    def highest(self, prefix: str) -> int:
        """The highest N of a `<prefix>-N` any task is keyed or aliased under in any case, or a stream is named by in lower, upper
        or capitalized case, 0 when none."""
        store, model = self._store, self._model
        if store is None or model is None:
            return 0
        number = re.compile(rf"{re.escape(prefix)}-(\d+)", re.IGNORECASE)
        with self._lock:
            aliases = list(self._aliases)
            held, after = self._highest.get(prefix, (0, 0))
        found = (number.fullmatch(alias) for alias in [*aliases, *model.alias_names()])
        numbered, last = store.highest_numbered(KIND, prefix, after)
        with self._lock:
            self._highest[prefix] = (max(held, numbered), last)
        return max([held, numbered, *(int(match[1]) for match in found if match)])

    def dependencies_of(self, ids: Collection[str]) -> dict[str, list[str]]:
        return self._model.dependencies_of(ids) if self._model is not None else {}

    def row(self, task: str) -> Row | None:
        """`task`'s row at its History's head, found by its id, then an alias, then its id in any case; None for a task with
        no History. The row is shared: a reader copies what it keeps."""
        if (row := getattr(self._block, "rows", {}).get(task)) is not None:
            return row
        store = self._store
        if store is None or (key := self._key(task)) is None:
            return None
        with self._lock:
            held = self._rows.get(key)
        stored = False
        if held is None and self._engine is not None:
            with self._engine.connect() as db:  # the stored row and the Events past it, never the whole stream
                held = rows.load_at(db, key)[0]
            stored = held is not None
        return self._folded(key, held, stored, store.read(KIND, key, held["version"] if held else 0))

    @contextmanager
    def reading(self, tasks: Collection[str]) -> Generator[None]:
        """Within the block this thread's `row` answers each of `tasks` stored under that name from one read of them all,
        made on entry; any other name is read as `row` reads it."""
        self._block.rows = self._rows_of(tasks) if tasks else {}
        try:
            yield
        finally:
            self._block.rows = {}

    def _rows_of(self, tasks: Collection[str]) -> dict[str, Row]:
        store, engine = self._store, self._engine
        if store is None or engine is None:
            return {}
        with self._lock:
            held = {task: self._rows[task] for task in tasks if task in self._rows}
            # an alias another task answers to is left to `row`, which resolves it
            unread = [task for task in tasks if task not in held and task.casefold() not in self._aliases]
        with engine.connect() as db:
            stored = rows.load_many(db, unread)
        known = held | stored
        events = store.read_each(KIND, {task: row["version"] for task, row in known.items()})
        folded = {task: self._folded(task, row, task in stored, events[task]) for task, row in known.items()}
        return {task: row for task, row in folded.items() if row is not None}

    def _folded(self, key: str, held: Row | None, stored: bool, events: Sequence[StoredEvent]) -> Row | None:
        # `stored` says `held` was just read, so it is no one else's and is folded onto in place
        if not events and not stored:
            return held
        row = held if stored else copy.deepcopy(held) if held else None
        states = engine_index(self._engine, TASK_MACHINE) if events and self._engine is not None else None
        for event in events:
            row = apply(row, event, strict=False, states=states)  # a row held in this process alone
        assert row is not None  # a stored row, or at least one event was folded
        with self._lock:
            self._rows.pop(key, None)
            self._rows[key] = row
            while len(self._rows) > _KEPT:
                del self._rows[next(iter(self._rows))]
            for alias in row["aliases"]:
                self._aliases[alias.casefold()] = key
        return row

    def _key(self, task: str) -> str | None:
        store, model = self._store, self._model
        if store is None or model is None:
            return None
        with self._lock:
            if task in self._rows:
                return task
            aliased = self._aliases.get(task.casefold())
        if store.head(KIND, task):
            return task
        if aliased:
            return aliased
        found = model.task(task)
        return str(found["id"]) if found else None
