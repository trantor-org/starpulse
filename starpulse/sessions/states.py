"""Every harness's sessions bound to a task, each with the state its row holds, and the changes of that state."""

import threading
import time
from collections.abc import Callable, Collection, Mapping, Sequence
from datetime import UTC, datetime
from functools import partial
from typing import Any

from sqlalchemy import Engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from starpulse.contracts.values.store_values import Activity, SessionState
from starpulse.event_log.log.event_log import Entry, EventLog
from starpulse.event_log.log.events import STREAM
from starpulse.event_log.readmodel.machine.fold import event_of
from starpulse.event_log.readmodel.read_model import ReadModel
from starpulse.event_log.schema.stamps import iso
from starpulse.event_log.sessions import tasks as session_tasks
from starpulse.event_log.sessions.claude_sessions import MISS_TTL_S
from starpulse.event_log.sessions.tasks import PAIRS_SIGNAL
from starpulse.event_log.wakes.wake import StopEvent
from starpulse.harness.model.harness import HARNESS
from starpulse.sessions.identity import conversation
from starpulse.sessions.ports.harness import NO_MACHINE, Account, Reach, SessionHarness

__all__ = ["SessionChanges", "SessionStates", "holder_activity"]


def _asked(bound: Any, now: float) -> tuple[str, float]:
    """The id `bound` runs under, and the moment since which a missing transcript is known to be missing: when it settled
    or ended, else halfway back to when it was bound, so one that never appears is looked for ever less often."""
    if stopped := max(filter(None, (bound.settled_on, bound.ended_on)), default=None):
        return bound.runs, stopped.timestamp()
    since = bound.bound_on.timestamp() if bound.bound_on else 0.0
    return bound.runs, now - max((now - since) / 2, MISS_TTL_S)


def _last_start(engine: Engine, task: str, ids: Collection[str | None]) -> str | None:
    """When a session of `ids` last started a turn, by the harness trail of `task`."""
    trail = (ReadModel(engine).machine_task(HARNESS.name, task) or {}).get("trail") or ()
    starts = [  # the task's trail also holds other sessions' starts
        step["at"]
        for step in trail
        if step["event"] == "SESSION_STARTED" and (step.get("data") or {}).get("session") in ids
    ]
    return iso(max(starts)) if starts else None


def holder_activity(
    engine: Engine,
    harnesses: Mapping[str, SessionHarness],
    holder: str,
    continuation: str,
    now: float,
    reach: Reach = NO_MACHINE,
    redraw: Callable[[str], object] = lambda task: None,
) -> dict[str, Any]:
    """What the conversation holding a task is doing, as its hooks last told and its row keeps: at work since its newest
    start, or idle since its settle; `unknown` for one that ended or has no row. Its last message is its transcript's.
    Where `reach` finds its machine that one is read without waiting, and `redraw` is told the task once it is new."""
    rows = (session_tasks.session_row(engine, session) for session in conversation(holder, continuation))
    found = next((named for named in rows if named and session_tasks.is_open(named[1])), None)
    if found is None:
        return {"state": Activity.UNKNOWN}
    harness, row = found
    session = row.harness_ids[-1] if row.harness_ids else row.session
    turn = f"{row.state} {row.settled_on}"
    message = harnesses[harness].last_message(session, reach, turn, partial(redraw, row.task))
    said = {"session": session, **message}
    if row.state == SessionState.SETTLED:
        idle_s = max(0, int(now - row.settled_on.timestamp()))
        return {"state": Activity.IDLE, "last_turn_at": iso(row.settled_on), "idle_s": idle_s, **said}
    started = _last_start(engine, row.task, {row.session, *(row.harness_ids or ()), None})
    return {"state": Activity.WORKING, **({"last_turn_at": started} if started else {}), **said}


class SessionStates:
    """`rows`: `{id, session, harness, task, state, lastTurnAt, abilities}` of each session, `state` its row's: `working`,
    `settled`, `stopped` (ended, and its task kept it) or `ended`; `abilities` what its harness can do. A settled
    one also has `stopsOn`, when `planned` says its task's session is stopped. A session on one of `accounts` that
    names an adapter runs on a machine this disk says nothing of: its last turn is its hooks'."""

    def __init__(
        self,
        engine: Engine,
        harnesses: Mapping[str, SessionHarness],
        planned: Callable[[], Mapping[str, float]] = lambda: {},
        accounts: Sequence[Account] = (),
        unreachable: Callable[[], Mapping[str, str]] = lambda: {},
    ) -> None:
        self._engine, self._harnesses, self._planned = engine, harnesses, planned
        self._unreachable = unreachable
        self._reached = frozenset((account.harness, account.name) for account in accounts if account.adapter)

    def pairs_since(self, since: int) -> tuple[int, set[str]]:
        """The newest change of a session's pair, and each task a session of which changed its pair after `since`."""
        return session_tasks.pairs_since(self._engine, since)

    def task_of(self, session: str) -> str | None:
        """The task `session` is bound to, by any harness."""
        with self._engine.connect() as db:
            return next(filter(None, (session_tasks.bound(db, name, session)[0] for name in self._harnesses)), None)

    def rows(
        self, task: str | None = None, *, ids: Collection[str] = (), sessions: Collection[str] = ()
    ) -> list[dict[str, Any]]:
        """The sessions bound to `task` (a key or a UUID), or to any open task, oldest binding first; with no `task`,
        then those of each ended task whose session is still to be stopped. With `ids` (row UUIDs) or `sessions` (the
        ids a harness calls them now), only those, whatever their task's state."""
        now = time.time()
        planned, unreachable = self._planned(), self._unreachable()
        if ids or sessions:
            listed = session_tasks.named(self._engine, ids, sessions)
            # the sessions those named took over from need not be among them
            tasks = {bound.uuid for bound in listed if bound.replaces}
            records = [record for uuid in tasks for record in session_tasks.listed(self._engine, uuid)]
        else:
            listed = session_tasks.listed(self._engine, task, detailed=True)
            if task is None:
                held = {bound.key for bound in listed}
                listed += [
                    bound
                    for name in planned
                    if name not in held
                    for bound in session_tasks.listed(self._engine, name, detailed=True)
                ]
            records = listed
        turns = {
            name: iter(harness.last_turns([_asked(bound, now) for bound in listed if bound.harness == name], now))
            for name, harness in self._harnesses.items()
        }
        replaced = {(bound.uuid, name): bound.id for bound in records for name in (bound.session, bound.runs)}
        return [
            self._row(bound, next(turns[bound.harness]), planned.get(bound.key), unreachable.get(bound.session))
            | {
                "id": bound.id,
                "replacesId": replaced.get((bound.uuid, bound.replaces)),
                "dispatchedOn": bound.dispatched_on and iso(bound.dispatched_on),
                "model": bound.model,
                "effort": bound.effort,
                "reason": bound.reason,
                "profileChanges": [change | {"changedOn": iso(change["changedOn"])} for change in bound.changes],
                "sizing": bound.sizing,
            }
            for bound in listed
        ]

    def _row(
        self, bound: Any, last_turn_at: str | None, stops_at: float | None, unreachable: str | None
    ) -> dict[str, Any]:
        if (bound.harness, bound.account) in self._reached:  # a copy of its transcript on this disk may be stale
            working = bound.state == SessionState.WORKING
            started = _last_start(self._engine, bound.key, {bound.session, bound.runs, None}) if working else None
            ended = bound.settled_on or bound.ended_on
            # where the hooks told no start of a turn it works, their last end of one stands
            last_turn_at = started or (ended and iso(ended))
        return {
            "id": bound.id,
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
            "unreachable": unreachable,
        }


def _shown(row: Mapping[str, Any]) -> tuple[Any, ...]:
    return row["state"], row["stopsOn"], row["unreachable"], row.get("model"), row.get("effort")


class SessionChanges:
    """Publishes a `session` change when a harness event finds a session of its task in another state, when its planned
    stop changes, when it is marked unreachable or reached again, and when its model or effort changes, and none for a
    turn that leaves them all. It reads each open task's sessions once as it starts, so a restart sends none of them
    again."""

    def __init__(self, states: SessionStates, log: EventLog, publish: Callable[[str, dict], None]) -> None:
        self._states, self._publish_change, self._log = states, publish, log
        self._reader = log.read("session-states", [STREAM], live=True)
        self._sending = threading.Lock()  # held from the read to the send, so an older read is never sent last
        self._paired = states.pairs_since(0)[0]  # ahead of the rows, so a change between the two is read again
        self._sent = {(row["harness"], row["session"]): _shown(row) for row in states.rows()}

    def publish_changes(self) -> None:
        """Publish what the events that have arrived, and the pairs written since, changed."""
        self._reader.catch_up(self._publish)
        self._publish_pairs()

    def follow(self, stop: StopEvent) -> threading.Thread:
        """Publish each event's changes as it arrives, and each change of a pair as it is committed, on threads, until
        `stop`."""
        paired = (stop, self._publish_pairs, "sessions: the changed models were not read", PAIRS_SIGNAL)
        threading.Thread(target=self._log.run_on_wake, args=paired, name="session-pairs", daemon=True).start()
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

    def _publish_pairs(self) -> None:
        since, tasks = self._states.pairs_since(self._paired)
        for task in tasks:
            self._send_changed(task)
        self._paired = since  # after the sends, so a read that failed is made again

    def replan(self, tasks: Collection[str]) -> None:
        """Publish each session of `tasks` whose planned stop changed."""
        for task in tasks:
            self._send_changed(task)

    def reached(self, sessions: Collection[str]) -> None:
        """Publish each session of the tasks of `sessions`, whose unreachable marks changed."""
        for task in {task for session in sessions if (task := self._states.task_of(session))}:
            self._send_changed(task)

    def _send_changed(self, task: str) -> None:
        with self._sending:
            for row in self._states.rows(task):
                key, shown = (row["harness"], row["session"]), _shown(row)
                if self._sent.get(key) != shown:
                    self._sent[key] = shown
                    self._publish_change("session", row)
