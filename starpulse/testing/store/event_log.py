"""A scratch event log over a migrated SQLite store, and a machine event appended to it, for a test of a consumer.

`publish_machine_event` reads the entry back through `memory_stream.appended`, so the test runs inside `streamed()`."""

from pathlib import Path
from typing import Any

from starpulse.event_log.database.migrate import migrate
from starpulse.event_log.log import events
from starpulse.event_log.log.event_log import Entry, EventLog, store_engine
from starpulse.testing.bridge.memory_stream import appended

__all__ = ["migrated", "publish_machine_event", "retire", "scratch_log"]


def migrated(url: str) -> str:
    """Migrate the store at `url` to the current schema, and return `url`."""
    engine = store_engine(url)
    migrate(engine)
    engine.dispose()
    return url


def scratch_log(base: Path, name: str = "events.sqlite") -> EventLog:
    """An event log over a migrated SQLite store at `base/name`."""
    return EventLog(migrated(f"sqlite:///{base / name}"))


def publish_machine_event(
    log: EventLog, machine: str, event: str, *, actor: str, task: str, data: dict[str, Any] | None = None
) -> Entry:
    """Append `event` of `machine` for `task` to `log` as `actor`, and return the entry the log took."""
    seen = max((entry.id for entry in appended(log, events.STREAM)), default=0)
    events.publish(machine, event, actor=actor, task=task, data=data, log=log)
    (entry,) = (entry for entry in appended(log, events.STREAM) if entry.id > seen)
    return entry


def retire(log: EventLog) -> None:
    """Close `log` at its test's end, for good. A closed log watches commits again on its next use, so a thread of that
    test still running and calling it late would start a watch the test running then is failed for."""
    # Under the lock, so a caller already waiting in `_watch` reads the watch as running and starts none.
    with log._lock:  # noqa: SLF001
        if log._unwatch is not None:  # noqa: SLF001
            log._unwatch()  # noqa: SLF001
            log._unwatch = None  # noqa: SLF001
        log._watching = True  # noqa: SLF001
    log.close()
