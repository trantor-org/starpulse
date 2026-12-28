"""Every harness's sessions bound to a task, each with the state its row holds, and the changes of that state."""

import threading
import time
from collections.abc import Callable, Mapping
from typing import Any

from sqlalchemy import Engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from starpulse.event_log.log.event_log import Entry, EventLog
from starpulse.event_log.log.events import STREAM
from starpulse.event_log.readmodel.machine_fold import event_of
from starpulse.event_log.schema.stamps import iso
from starpulse.event_log.sessions import tasks as session_tasks
from starpulse.event_log.wakes.wake import StopEvent
from starpulse.harness.model.harness import HARNESS
from starpulse.sessions.ports.harness import SessionHarness

__all__ = ["SessionChanges", "SessionStates"]


def _asked(bound: Any) -> tuple[str, float | None]:
    stopped = max(filter(None, (bound.settled_on, bound.ended_on)), default=None)
    return bound.runs, stopped and stopped.timestamp()


class SessionStates:
    """`rows`: `{session, harness, task, state, lastTurnAt, abilities}` of each session, `state` its row's: `working`,
    `settled`, `stopped` (ended, and its task kept it) or `ended`; `abilities` what its harness can do."""

    def __init__(self, engine: Engine, harnesses: Mapping[str, SessionHarness]) -> None:
        self._engine, self._harnesses = engine, harnesses

    def task_of(self, session: str) -> str | None:
        """The task `session` is bound to, by any harness."""
        with self._engine.connect() as db:
            return next(filter(None, (session_tasks.bound(db, name, session)[0] for name in self._harnesses)), None)

    def rows(self, task: str | None = None) -> list[dict[str, Any]]:
        """The sessions bound to `task` (a key or a UUID), or to any open task, oldest binding first."""
        now = time.time()
        listed = session_tasks.listed(self._engine, task)
        turns = {
            name: iter(harness.last_turns([_asked(bound) for bound in listed if bound.harness == name], now))
            for name, harness in self._harnesses.items()
        }
        return [self._row(bound, next(turns[bound.harness])) for bound in listed]

    def _row(self, bound: Any, last_turn_at: str | None) -> dict[str, Any]:
        return {
            "session": bound.session,
            "runs": bound.runs,
            "harness": bound.harness,
            "abilities": list(self._harnesses[bound.harness].abilities),
            "task": {"uuid": bound.uuid, "key": bound.key},
            "state": bound.state,
            "lastTurnAt": last_turn_at,
            "settledOn": bound.settled_on and iso(bound.settled_on),
            "endedOn": bound.ended_on and iso(bound.ended_on),
            "account": bound.account,
            "terminal": bound.terminal,
        }


class SessionChanges:
    """Publishes a `session` change when a harness event finds a session of its task in another state, and none for a turn
    that leaves it. It reads each open task's sessions once as it starts, so a restart sends none of them again."""

    def __init__(self, states: SessionStates, log: EventLog, publish: Callable[[str, dict], None]) -> None:
        self._states, self._publish_change = states, publish
        self._reader = log.read("session-states", [STREAM], live=True)
        self._sent = {(row["harness"], row["session"]): row["state"] for row in states.rows()}

    def publish_changes(self) -> None:
        """Publish what the events that have arrived changed."""
        self._reader.catch_up(self._publish)

    def follow(self, stop: StopEvent) -> threading.Thread:
        """Publish each event's changes as it arrives, on a thread, until `stop`."""
        thread = threading.Thread(
            target=self._reader.run,
            args=(self._publish, stop, (OperationalError, PoolTimeoutError)),
            name="session-changes",
            daemon=True,
        )
        thread.start()
        return thread

    def _publish(self, entry: Entry) -> None:
        event = event_of(entry.fields)
        if event is None or event.machine != HARNESS.name:
            return
        named = (event.data or {}).get("session")
        # an exit of a session that holds no task any more names no task, though the session stays bound to one
        if not (task := event.task or (named and self._states.task_of(named))):
            return
        for row in self._states.rows(task):
            key = (row["harness"], row["session"])
            if self._sent.get(key) != row["state"]:
                self._sent[key] = row["state"]
                self._publish_change("session", row)
