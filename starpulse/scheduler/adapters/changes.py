"""Follow the read model for the Scheduler's task deltas, which its loop wakes on, without folding a board."""

import threading
from typing import TYPE_CHECKING, Protocol

from starpulse.event_log.readmodel.signals import FOLDED_ROWS
from starpulse.event_log.wake import StopEvent

if TYPE_CHECKING:
    from starpulse.event_log.event_log import EventLog


class _Feed(Protocol):
    def follow_read_model(self) -> int: ...


def follow_changes(feed: _Feed, stop: StopEvent, log: EventLog) -> threading.Thread:
    """Run `feed.follow_read_model` on each wake of `log` on a daemon thread until `stop`; a pass that raises is logged
    and run again."""
    thread = threading.Thread(
        target=log.run_on_wake,
        args=(stop, feed.follow_read_model, "scheduler: the change poll failed", FOLDED_ROWS),
        name="scheduler-changes",
        daemon=True,
    )
    thread.start()
    return thread
