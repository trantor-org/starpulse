"""When each task's session was last heard, the tool calls it has open and the silences it left, kept in the `state`
bucket.

The session ledger's fold sees every record an export carries (`api_request` and a tool decision as much as a tool
result), so it notes the last record time of the task its session is bound to here: one entry per task, `{"at", "calls",
"since", "quiet"}`. A Cursor session exports none, so the API process notes each call its hooks post, as a decision and
then a result. `quiet` holds each silence over `QUIET_S` as `[from, to]`: the time no record's work covers (a
record ran for its `seconds` up to its time), from 0 before the first record. It is None for a task noted before
silences were kept. `calls` counts the tool decisions accepted and not yet answered by a result, and `since` is when the oldest of them
began. A reader of a session's liveness asks `at` (a gauge, the scheduler's dead-session rule, a nudge) with one read of the
task's entry; nothing is written per record: an entry is rewritten when `at` has moved `WRITE_EVERY_S`, its silences
changed or the session began or ended a tool call.
"""

import math
import threading
import time
from collections.abc import Callable, Iterable, Sequence
from typing import Any

from starpulse.contracts.sessions.signals import Signal
from starpulse.event_log.state import kept
from starpulse.event_log.state.bucket import Bucket

__all__ = ["ACTIVITY", "Activity", "QUIET_S", "WRITE_EVERY_S", "entry", "quiet", "without"]

ACTIVITY = "session.activity"
#: An entry is rewritten at most this often while its session only works; every wait the readers judge is longer.
WRITE_EVERY_S = 30.0
#: The shortest silence kept.
QUIET_S = 60.0
#: An entry of a task whose session sent nothing for this long is dropped on the next write. A task waits days in Review
#: before it is done, and its silences are read then.
_KEPT_S = 14 * 24 * 3600.0
_PRUNE_EVERY_S = 3600.0
_DECISION, _RESULT = "decision", "tool"


def entry(state: Bucket, task: str) -> dict[str, Any]:
    """The activity `task`'s session last noted: `at`, `calls`, `since` and, when kept, `quiet`; `at` is 0 when it
    noted none."""
    held = kept.load(state, kept.key(ACTIVITY, task))
    return {"at": 0.0, "calls": 0, "since": None, **(held if isinstance(held, dict) else {})}


def quiet(state: Bucket, task: str) -> list[tuple[float, float]] | None:
    """The silences of `task`'s session, oldest first, the last one open-ended after its newest record; None when it
    noted no record or not every silence was kept."""
    held = entry(state, task)
    if not held["at"] or held.get("quiet") is None:
        return None
    return [*((start, end) for start, end in held["quiet"]), (held["at"], math.inf)]


def without(silences: Iterable[Sequence[float]], start: float, end: float, shortest: float = 0.0) -> list[list[float]]:
    """`silences` less the time from `start` to `end`, keeping each piece longer than `shortest`."""
    return [
        piece
        for began, ended in silences
        for piece in ([began, min(ended, start)], [max(began, end), ended])
        if piece[1] - piece[0] > shortest
    ]


def _heard(silences: list[list[float]], last: float, start: float, end: float) -> list[list[float]]:
    """`silences` once a record that ran from `start` to `end` is heard, the newest record before it at `last`."""
    if start - last > QUIET_S:
        return [*silences, [last, start]]
    return without(silences, start, end, QUIET_S)


class Activity:
    """Notes the signals each fold or hook post brings under the task they belong to. One task can be heard by two
    processes' instances, as its session changes harness."""

    def __init__(self, state: Bucket, clock: Callable[[], float] = time.time) -> None:
        self._state, self._clock = state, clock
        self._held: dict[str, dict[str, Any]] = {}  # each task's entry as of the newest record
        self._written: dict[str, dict[str, Any]] = {}  # what this process last wrote or read, per task
        self._pruned = 0.0
        self._noting = threading.Lock()  # a session's parallel calls post at once

    def note(self, task: str, found: Iterable[Signal]) -> None:
        """Move `task`'s entry to the latest of `found`, the tool calls it opens and closes and the silences it leaves."""
        found = sorted(found, key=lambda signal: signal.time)
        if not found:
            return
        with self._noting:
            self._note(task, found)

    def _note(self, task: str, found: list[Signal]) -> None:
        stored = entry(self._state, task)
        held = self._held.get(task)
        if held is None or stored != self._written[task]:  # another process wrote it since: its entry is the newer
            held = self._written[task] = stored
        written = self._written[task]
        calls, since = int(held["calls"]), held["since"]
        at, silences = held["at"], held.get("quiet", None if held["at"] else [])
        for signal in found:
            if signal.kind == _DECISION and signal.ok:
                calls, since = calls + 1, signal.time if calls == 0 else since
            elif signal.kind == _RESULT and calls:
                calls = calls - 1
                since = since if calls else None
            if silences is not None:
                silences = _heard(silences, at, signal.time - signal.seconds, signal.time)
            at = max(at, signal.time)
        fresh = self._held[task] = {"at": at, "calls": calls, "since": since, "quiet": silences}
        if (
            (calls > 0) != (written["calls"] > 0)
            or at - written["at"] >= WRITE_EVERY_S
            or silences != written.get("quiet")
            or not written["at"]
        ):
            kept.keep_entry(self._state, ACTIVITY, task, fresh)
            self._written[task] = fresh
            self._prune()

    def _prune(self) -> None:
        now = self._clock()
        if now - self._pruned < _PRUNE_EVERY_S:
            return
        self._pruned = now
        for task, row in kept.load_map(self._state, ACTIVITY).items():
            if isinstance(row, dict) and now - row.get("at", 0.0) > _KEPT_S:
                kept.swap_entry(
                    self._state, ACTIVITY, task, lambda held: None if held and held["at"] <= now - _KEPT_S else held
                )
                self._held.pop(task, None)
                self._written.pop(task, None)
