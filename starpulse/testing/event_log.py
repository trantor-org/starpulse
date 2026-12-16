"""A scratch event log over a migrated SQLite store, and a machine event appended to it, for a test of a consumer.

`publish_machine_event` reads the entry back through `memory_stream.appended`, so the test runs inside `streamed()`."""

from pathlib import Path
from typing import Any

from sqlalchemy import create_engine

from starpulse.event_log import events
from starpulse.event_log.event_log import Entry, EventLog
from starpulse.event_log.migrate import migrate
from starpulse.testing.memory_stream import appended

__all__ = ["migrated", "publish_machine_event", "scratch_log"]


def migrated(url: str) -> str:
    """Migrate the store at `url` to the current schema, and return `url`."""
    engine = create_engine(url)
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
    events.publish(machine, event, actor=actor, task=task, data=data, log=log)
    (entry,) = appended(log, events.STREAM)
    return entry
