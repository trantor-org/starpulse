"""When each task's session last sent an OTel record, and the tool calls it has open, kept in the `state` bucket.

The session ledger's fold sees every record an export carries (`api_request` and a tool decision as much as a tool
result), so it notes the last record time of the task its session is bound to here: one entry per task, `{"at", "calls",
"since"}`. `calls` counts the tool decisions accepted and not yet answered by a result, and `since` is when the oldest of them
began. A reader of a session's liveness asks `at` (a gauge, the scheduler's dead-session rule, a nudge) with one read of the
task's entry; nothing is written per record: an entry is rewritten when `at` has moved `WRITE_EVERY_S` or the session
began or ended a tool call.
"""

import time
from collections.abc import Callable, Iterable
from typing import Any

from starpulse.contracts.signals import Signal
from starpulse.event_log import kept
from starpulse.event_log.bucket import Bucket

__all__ = ["ACTIVITY", "Activity", "WRITE_EVERY_S", "entry"]

ACTIVITY = "session.activity"
#: An entry is rewritten at most this often while its session only works; every wait the readers judge is longer.
WRITE_EVERY_S = 30.0
#: An entry of a task whose session sent nothing for this long is dropped on the next write.
_KEPT_S = 3 * 24 * 3600.0
_PRUNE_EVERY_S = 3600.0
_DECISION, _RESULT = "decision", "tool"


def entry(state: Bucket, task: str) -> dict[str, Any]:
    """The activity `task`'s session last noted: `at`, `calls` and `since`; `at` is 0 when it noted none."""
    held = kept.load(state, kept.key(ACTIVITY, task))
    return {"at": 0.0, "calls": 0, "since": None, **(held if isinstance(held, dict) else {})}


class Activity:
    """Notes the signals each fold brings under the task they belong to."""

    def __init__(self, state: Bucket, clock: Callable[[], float] = time.time) -> None:
        self._state, self._clock = state, clock
        self._held: dict[str, dict[str, Any]] = {}  # what this process last wrote, per task
        self._pruned = 0.0

    def note(self, task: str, found: Iterable[Signal]) -> None:
        """Move `task`'s entry to the latest of `found` and the tool calls it opens and closes."""
        found = sorted(found, key=lambda signal: signal.time)
        if not found:
            return
        held = self._held.get(task) or entry(self._state, task)
        calls, since = int(held["calls"]), held["since"]
        for signal in found:
            if signal.kind == _DECISION and signal.ok:
                calls, since = calls + 1, signal.time if calls == 0 else since
            elif signal.kind == _RESULT and calls:
                calls = calls - 1
                since = since if calls else None
        at = max(held["at"], found[-1].time)
        fresh = {"at": at, "calls": calls, "since": since}
        if (calls > 0) != (held["calls"] > 0) or at - held["at"] >= WRITE_EVERY_S or not held["at"]:
            kept.keep_entry(self._state, ACTIVITY, task, fresh)
            self._held[task] = fresh
            self._prune()
        else:
            self._held[task] = {**held, "calls": calls, "since": since}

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
