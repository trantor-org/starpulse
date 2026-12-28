"""The `runs` deltas: for each event the Run History takes, the row of the job it moved."""

import threading
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from sqlalchemy.exc import OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from starpulse.board.model.board_feed import BoardFeed
from starpulse.event_log.wakes.wake import StopEvent
from starpulse.runs.model import run_events

if TYPE_CHECKING:
    from starpulse.event_log.log.event_log import Entry, EventLog


class RunDeltas:
    """Publishes a `runs` delta of what `announce` makes of the job `<instance>/<workflow>` each `runs:events` entry a
    live reader is given names, so an open Jobs stream redraws it without a read; none when it makes nothing. The reader
    starts at the newest entry: a page that connects reads the jobs it needs from the read model, never from a replay of
    the stream."""

    def __init__(self, feed: BoardFeed, log: EventLog, announce: Callable[[str], dict[str, Any] | None]) -> None:
        self._feed = feed
        self._announce = announce
        self._reader = log.read("run-deltas", [run_events.STREAM], live=True)

    def follow(self, stop: StopEvent) -> threading.Thread:
        """Publish each entry's delta as it arrives, on a thread, until `stop`."""
        thread = threading.Thread(
            target=self._reader.run,
            args=(self._publish, stop, (OperationalError, PoolTimeoutError)),
            name="run-deltas",
            daemon=True,
        )
        thread.start()
        return thread

    def _publish(self, entry: Entry) -> None:
        if (
            (instance := entry.fields.get("instance"))
            and (workflow := entry.fields.get("workflow"))
            and (change := self._announce(f"{instance}/{workflow}"))
        ):
            self._feed.publish("runs", change)
