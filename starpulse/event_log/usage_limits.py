"""The task sessions that stopped on their Claude account's usage limit and that the task actor has not yet answered.

A session's `StopFailure` hook reports the stop to the Claude Code receiver, which keeps it here as one `stopped` state
entry for the task. The task actor follows the state, answers each stop once (a move to an account with room, or a wait
for room) and takes the entry back, so the hook and the session-start service never decide a resume themselves.
"""

import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # annotation only: the event log opens the database stack, which the pulls worker loads late
    from starpulse.event_log.event_log import EventLog
    from starpulse.event_log.wake import StopEvent

STOPPED = "usage-limits.stopped"


def report(log: EventLog, task: str, session: str, until: float, at: float | None = None) -> None:
    """Keep `task`'s session `session` as stopped on a usage limit its account lifts at `until`, heard at `at` (now)."""
    log.put_state_entry(STOPPED, task, {"session": session, "until": until, "at": time.time() if at is None else at})


def stopped(log: EventLog) -> dict[str, dict[str, Any]]:
    """Each task whose usage-limit stop is not yet answered: its `session`, the `until` epoch its account is full to,
    and the `at` it was heard."""
    _, kept = log.state(STOPPED)
    return {task: row for task, row in kept.items() if isinstance(row, dict)} if isinstance(kept, dict) else {}


def settle(log: EventLog, task: str, at: float) -> None:
    """Take `task`'s answered stop, heard at `at`, back: a stop heard again since, at another `at`, stays."""
    log.clear_state_entry_at(STOPPED, task, at)


def follow(heard: Callable[[], None], log: EventLog, stop: StopEvent) -> None:
    """Call `heard` at each change of the stops and once now, for a stop heard while the actor was down."""
    log.follow_state(STOPPED, heard, stop, thread_name="task-actor-limits", catch_up=True)
