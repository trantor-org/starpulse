"""Tell a feed's pages of each task and machine row that changed."""

import threading
from typing import TYPE_CHECKING, Protocol

from starpulse.event_log.readmodel.signals import FOLDED_ROWS
from starpulse.event_log.wake import StopEvent

if TYPE_CHECKING:
    from starpulse.event_log.event_log import EventLog


class _Feed(Protocol):
    def follow_read_model(self) -> int: ...


def follow(feed: _Feed, stop: StopEvent, log: EventLog) -> threading.Thread:
    """Run `feed.follow_read_model` on each change of a task or machine row, on a daemon thread until `stop`; a pass that
    raises is logged and run again."""
    thread = threading.Thread(
        target=log.run_on_wake,
        args=(stop, feed.follow_read_model, "StarPulse: the read model pass failed", FOLDED_ROWS),
        name="read-model-follow",
        daemon=True,
    )
    thread.start()
    return thread
