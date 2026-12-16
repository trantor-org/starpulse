"""The `runs` deltas: one for each event the Run History takes, naming the job it moved."""

import threading
from typing import TYPE_CHECKING

from sqlalchemy.exc import OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from starpulse.board.model.board_feed import BoardFeed
from starpulse.event_log.wake import StopEvent
from starpulse.runs.model import run_events

if TYPE_CHECKING:
    from starpulse.event_log.event_log import Entry, EventLog


class RunDeltas:
    """Publishes a `runs` delta, `changed` naming `<instance>/<workflow>`, for each `runs:events` entry a live reader is
    given, so an open Jobs stream redraws that job from the Run read model. The reader starts at the newest entry: a page
    that connects reads the jobs it needs from the read model, never from a replay of the stream."""

    def __init__(self, feed: BoardFeed, log: EventLog) -> None:
        self._feed = feed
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
        if (instance := entry.fields.get("instance")) and (workflow := entry.fields.get("workflow")):
            self._feed.publish("runs", {"changed": [f"{instance}/{workflow}"]})
