"""Every harness's sessions bound to a task, each with the state its adapter reads, and the changes of that state."""

import threading
import time
from collections.abc import Callable, Mapping
from typing import Any

from sqlalchemy import Engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from starpulse.contracts.stamps import iso
from starpulse.event_log import session_tasks
from starpulse.event_log.event_log import Entry, EventLog
from starpulse.event_log.events import STREAM
from starpulse.event_log.readmodel.machine_fold import event_of
from starpulse.event_log.wake import StopEvent
from starpulse.harness.model.harness import HARNESS
from starpulse.sessions.ports.harness import SessionHarness

__all__ = ["SessionChanges", "SessionStates"]

#: The events that say the state of the session they name, which its transcript and process may still lag: a turn's
#: record is written after its hook, and a process outlives its `SessionEnd`.
_SAID = {"SESSION_STARTED": "working", "SESSION_SETTLED": "idle", "SESSION_ENDED": "ended"}


class SessionStates:
    """`rows`: `{session, harness, task, state, lastTurnAt}` of each session, `state` one of `working`, `idle`, `ended`
    (its process runs no more) and `unknown` (its adapter reports none)."""

    def __init__(self, engine: Engine, harnesses: Mapping[str, SessionHarness]) -> None:
        self._engine, self._harnesses = engine, harnesses

    def task_of(self, session: str) -> str | None:
        """The task `session` is bound to, by any harness."""
        with self._engine.connect() as db:
            return next(filter(None, (session_tasks.bound(db, name, session)[0] for name in self._harnesses)), None)

    def rows(self, task: str | None = None) -> list[dict[str, Any]]:
        """The sessions bound to `task` (a key or a UUID), or to any task not archived, oldest binding first."""
        now = time.time()
        return [self._row(bound, now) for bound in session_tasks.listed(self._engine, task)]

    def _row(self, bound: Any, now: float) -> dict[str, Any]:
        harness, state, at = self._harnesses[bound.harness], "unknown", None
        if found := harness.last_activity(bound.runs, now):
            state = found["state"] if harness.entrypoint(bound.runs) else "ended"
            at = found["last_turn_at"]
        return {
            "session": bound.session,
            "runs": bound.runs,
            "harness": bound.harness,
            "task": {"uuid": bound.uuid, "key": bound.key},
            "state": state,
            "lastTurnAt": at,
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
            if named in (row["session"], row["runs"]):
                row["state"] = _SAID.get(event.event, row["state"])
            key = (row["harness"], row["session"])
            if self._sent.get(key) != row["state"]:
                self._sent[key] = row["state"]
                self._publish_change("session", row)
