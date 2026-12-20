"""The machines whose latest row lives in the `latest` bucket (`bucket.LATEST`), not in `machine_tasks`.

A harness session's state is rewritten on every event it sends, which would rewrite its `machine_tasks` row in SQLite each
time. Its row sits under `harness.<task>` as the JSON of the agent a placer folds (`machine_fold.Placer`). A write goes
through the bucket's compare-and-set swap, so two processes placing one task's events lose neither step; a point read
asks the bucket, and a read of several rows follows a watch, applied in memory.

Each engine has one `Latest`. A process names its bucket once (`use`); an engine opened before that has none, and `of` says
so rather than answer from an empty one.
"""

import json
import logging
import threading
from bisect import bisect_left, insort
from collections.abc import Callable, Collection
from typing import Any
from weakref import WeakKeyDictionary

from sqlalchemy import Engine

from starpulse.event_log import kept
from starpulse.event_log.bucket import Bucket, Changes
from starpulse.event_log.wake import StopEvent

__all__ = ["MACHINES", "Latest", "of", "use", "warm"]

#: The machines whose rows are kept here, not in `machine_tasks`.
MACHINES = frozenset({"harness"})

logger = logging.getLogger(__name__)

_LATEST: WeakKeyDictionary[Engine, Latest] = WeakKeyDictionary()
_OPEN: list[Callable[[], Bucket]] = []
_BY_KEY = 100  # the most tasks read by key (about 9 ms each) while the whole load (seconds) is the dearer
_OF = threading.Lock()  # opening a bucket takes a while: two threads asking for one engine's rows must open one


def use(open_bucket: Callable[[], Bucket]) -> None:
    """Have every engine this process opens from now on keep its latest rows in the bucket `open_bucket` returns, opened
    at the first use."""
    _OPEN[:] = [open_bucket]


def of(engine: Engine) -> Latest:
    """The latest rows of the database `engine` is open on."""
    with _OF:
        if (held := _LATEST.get(engine)) is None:
            if not _OPEN:
                raise RuntimeError("no bucket holds the latest rows: the process never called latest.use")
            held = _LATEST[engine] = Latest(_OPEN[0]())
        return held


def warm(engine: Engine) -> threading.Thread:
    """Load every row of `engine`'s database in the background, on the thread returned, so the first reader finds them held:
    the load takes seconds over a full bucket, which a reader on a start's critical path would wait out. A reader that comes first waits
    on the one load; a failed load is logged, and the first reader loads again."""

    def load() -> None:
        try:
            for machine in MACHINES:
                of(engine).agents(machine)
        except Exception:
            logger.warning("the latest rows were not warmed; the first read loads them", exc_info=True)

    loading = threading.Thread(target=load, name="latest-warm", daemon=True)
    loading.start()
    return loading


class Latest:
    def __init__(self, bucket: Bucket) -> None:
        self._bucket = bucket
        self._lock = threading.RLock()
        self._held: dict[str, dict[str, Any]] | None = None
        #: Each row held as when it was last active and its name, oldest first: a window of them walks no older row.
        self._recent: list[tuple[float, str]] = []

    def get(self, machine: str, task: str) -> dict[str, Any] | None:
        """The agent `machine` holds for `task`, read from the bucket itself: a caller that follows a write sees it."""
        raw = self._bucket.get(kept.key(machine, task))
        return None if raw is None else json.loads(raw)

    def many(self, machine: str, tasks: Collection[str]) -> dict[str, dict[str, Any]]:
        """The agent `machine` holds for each of `tasks` it places, by task, as the bucket's watch last applied them. Until
        every row is held, a few tasks are read by key, so a reader on a start's critical path does not wait out the load."""
        if self._held is None and len(tasks) <= _BY_KEY:
            found = {task: self.get(machine, task) for task in dict.fromkeys(tasks)}
        else:
            with self._lock:
                held = self._follow()
                found = {task: held.get(kept.key(machine, task)) for task in dict.fromkeys(tasks)}
        return {task: agent for task, agent in found.items() if agent is not None}

    def agents(self, machine: str, since: float | None = None, tasks: Collection[str] = ()) -> list[dict[str, Any]]:
        """Every agent `machine` holds, as the bucket's watch last applied them: a caller must not change them. With `since`,
        only those active at or after it, and those of `tasks` whenever they were; until every row is held, a window without
        `tasks` is the rows the bucket saw written since, read without the load."""
        prefix = f"{machine}."
        if since is not None and not tasks and self._held is None:
            written = self._bucket.entries(f"{prefix}>", since)
            agents = (json.loads(raw) for raw in written.values())
            return [agent for agent in agents if agent["active"] >= since]
        with self._lock:
            held = self._follow()
            names = (name for name in (held if since is None else self._since(since)) if name.startswith(prefix))
            named = (kept.key(machine, task) for task in tasks)
            return [held[name] for name in dict.fromkeys([*names, *named]) if name in held]

    def _since(self, since: float) -> list[str]:
        return [name for _, name in self._recent[bisect_left(self._recent, (since, "")) :]]

    def swap(self, machine: str, task: str, change: Callable[[dict[str, Any] | None], dict[str, Any] | None]) -> None:
        """Replace the agent `machine` holds for `task` with `change` of it (None when it holds none), dropping it when
        `change` returns None. A write by another process in between runs `change` again on that one."""

        def apply(raw: bytes | None) -> bytes | None:
            changed = change(None if raw is None else json.loads(raw))
            return None if changed is None else json.dumps(changed).encode()

        self._bucket.swap(kept.key(machine, task), apply)

    def _follow(self) -> dict[str, dict[str, Any]]:
        """The rows held, read from the bucket at the first call (a watch hands its first set later, on its own thread) and
        kept current by a watch from then on."""
        if self._held is None:
            read_from = self._bucket.position()  # before the read, so a write beside it is handed again, never lost
            rows = self._bucket.entries()
            self._held = {name: json.loads(raw) for name, raw in rows.items()}
            self._recent = sorted((agent["active"], name) for name, agent in self._held.items())
            # a whole replay is every row again: handing 30,000 of them holds the GIL for seconds of a server's start
            self._bucket.watch(self._apply, StopEvent(), ">", after=read_from, held=rows)
        return self._held

    def _apply(self, changes: Changes) -> None:
        with self._lock:
            held = self._follow()
            for name, raw in changes.items():
                if (old := held.pop(name, None)) is not None:
                    del self._recent[bisect_left(self._recent, (old["active"], name))]
                if raw is not None:
                    held[name] = agent = json.loads(raw)
                    insort(self._recent, (agent["active"], name))
