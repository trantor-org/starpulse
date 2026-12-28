"""`starpulse_store_write_wait_seconds{process}` and `starpulse_store_write_hold_seconds{process}`: how long each write
transaction of the store waited for the write lock, and how long it then held it.

`TimedConnection` times them on every connection `store_engine` opens. A write pysqlite would open a transaction for
takes the lock in its own `BEGIN IMMEDIATE` first, so its wait is never counted in its hold. A statement that commits
itself takes and drops the lock inside one call, recorded whole as wait with no hold: taking its lock apart would hold
it across Python. A write the writer makes is observed by its caller as `writer`: its wait for the writer, from the send
to the start of its work, and the hold of the whole batch it committed in. Nothing is observed while the lock is held."""

import sqlite3
import time
from collections.abc import Callable
from typing import Any, Self, cast

from prometheus_client import Histogram

__all__ = ["TimedConnection", "observe"]

#: From an uncontended lock's microseconds to the 30 s a write waits on it; 50 ms is the wait the alert bounds.
_BUCKETS_S = (0.001, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0)
_WAIT = Histogram(
    "starpulse_store_write_wait_seconds",
    "Seconds a store write waited for the write lock, by the writing process",
    ["process"],
    buckets=_BUCKETS_S,
)
_HOLD = Histogram(
    "starpulse_store_write_hold_seconds",
    "Seconds a store write transaction held the write lock, by the writing process",
    ["process"],
    buckets=_BUCKETS_S,
)
#: The statements pysqlite opens a transaction before, and those that take the write lock as they run.
_WRITES = ("insert", "update", "delete", "replace")
_TAKES = ("begin immediate", "begin exclusive")
_clock = time.perf_counter


def observe(process: str, waited: float, held: float | None = None) -> None:
    """Record a write of `process` that waited `waited` seconds for the lock and held it `held`, None when no hold of it
    was timed."""
    _WAIT.labels(process).observe(waited)
    if held is not None:
        _HOLD.labels(process).observe(held)


class _Cursor(sqlite3.Cursor):
    def execute(self, sql: str, parameters: Any = (), /) -> Self:
        cast("TimedConnection", self.connection).timed(super().execute, sql, parameters)
        return self

    def executemany(self, sql: str, parameters: Any, /) -> Self:
        cast("TimedConnection", self.connection).timed(super().executemany, sql, parameters)
        return self


class TimedConnection(sqlite3.Connection):
    """A store connection that times its writes, under the name `process` answers as each is recorded."""

    def __init__(self, *args: Any, process: Callable[[], str], **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._process = process
        self._locked: tuple[float, float] | None = None  # the open write's wait, and when it took the lock

    def cursor(self, factory: Any = _Cursor) -> Any:
        return super().cursor(factory)

    def commit(self) -> None:
        try:
            super().commit()
        finally:
            self._released()

    def rollback(self) -> None:
        try:
            super().rollback()
        finally:
            self._released()

    def timed(self, run: Callable[[str, Any], object], sql: str, parameters: Any) -> None:
        """`run(sql, parameters)`, timing the lock it takes or drops."""
        if not self.in_transaction:
            head = sql.lstrip()[:15].lower()
            if head.startswith(_TAKES):
                asked = _clock()
                try:
                    run(sql, parameters)
                except BaseException:
                    observe(self._process(), _clock() - asked)
                    raise
                locked = _clock()
                self._locked = locked - asked, locked
                return
            if not head.startswith(_WRITES):
                run(sql, parameters)
                return
            if self.isolation_level is None:  # it commits itself
                asked = _clock()
                try:
                    run(sql, parameters)
                finally:
                    observe(self._process(), _clock() - asked)
                return
            self.cursor().execute("BEGIN IMMEDIATE")  # `Connection.execute` would not come through here
        try:
            run(sql, parameters)
        finally:
            self._released()

    def _released(self) -> None:
        if self._locked and not self.in_transaction:
            waited, locked = self._locked
            self._locked = None
            observe(self._process(), waited, _clock() - locked)
