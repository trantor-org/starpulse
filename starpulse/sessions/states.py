"""Every harness's sessions bound to a task, each with the state its row holds, and the changes of that state."""

import threading
import time
from collections.abc import Callable, Collection, Mapping
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import Engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from starpulse.contracts.values.store_values import SessionState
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
    `settled`, `stopped` (ended, and its task kept it) or `ended`; `abilities` what its harness can do. A settled
    one also has `stopsOn`, when `planned` says its task's session is stopped."""

    def __init__(
        self,
        engine: Engine,
        harnesses: Mapping[str, SessionHarness],
        planned: Callable[[], Mapping[str, float]] = lambda: {},
    ) -> None:
        self._engine, self._harnesses, self._planned = engine, harnesses, planned

    def task_of(self, session: str) -> str | None:
        """The task `session` is bound to, by any harness."""
        with self._engine.connect() as db:
            return next(filter(None, (session_tasks.bound(db, name, session)[0] for name in self._harnesses)), None)

    def rows(self, task: str | None = None) -> list[dict[str, Any]]:
        """The sessions bound to `task` (a key or a UUID), or to any open task, oldest binding first; with no `task`,
        then those of each ended task whose session is still to be stopped."""
        now = time.time()
        planned = self._planned()
        listed = session_tasks.listed(self._engine, task)
        if task is None:
            held = {bound.key for bound in listed}
            listed += [
                bound for name in planned if name not in held for bound in session_tasks.listed(self._engine, name)
            ]
        turns = {
            name: iter(harness.last_turns([_asked(bound) for bound in listed if bound.harness == name], now))
            for name, harness in self._harnesses.items()
        }
        return [self._row(bound, next(turns[bound.harness]), planned.get(bound.key)) for bound in listed]

    def _row(self, bound: Any, last_turn_at: str | None, stops_at: float | None) -> dict[str, Any]:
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
            "stopsOn": iso(datetime.fromtimestamp(stops_at, UTC))
            if stops_at and bound.state == SessionState.SETTLED
            else None,
            "account": bound.account,
            "terminal": bound.terminal,
        }


class SessionChanges:
    """Publishes a `session` change when a harness event finds a session of its task in another state, or its
    planned stop changes, and none for a turn that leaves both. It reads each open task's sessions once as it starts, so
    a restart sends none of them again."""

    def __init__(self, states: SessionStates, log: EventLog, publish: Callable[[str, dict], None]) -> None:
        self._states, self._publish_change = states, publish
        self._reader = log.read("session-states", [STREAM], live=True)
        self._sending = threading.Lock()  # held from the read to the send, so an older read is never sent last
        self._sent = {(row["harness"], row["session"]): (row["state"], row["stopsOn"]) for row in states.rows()}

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
        self._send_changed(task)

    def replan(self, tasks: Collection[str]) -> None:
        """Publish each session of `tasks` whose planned stop changed."""
        for task in tasks:
            self._send_changed(task)

    def _send_changed(self, task: str) -> None:
        with self._sending:
            for row in self._states.rows(task):
                key, shown = (row["harness"], row["session"]), (row["state"], row["stopsOn"])
                if self._sent.get(key) != shown:
                    self._sent[key] = shown
                    self._publish_change("session", row)
