"""Each lifecycle machine's tasks, read from `machine_tasks`, and the `move` deltas for them.

Each machine event is placed on that table as it is appended (`event_log/readmodel/machine/place.py`), before the stream
carries it; a page reads the rows per request. A live reader of `machine:events` reads the row of each event's task, hands it to the feed, which
holds it (`board/model/feed/machine_index.py`), and publishes one `move` delta, so an open stream hears a machine move as
the snapshot draws it. A missed event leaves its task's row as held until the task's next one.
"""

import threading
from typing import TYPE_CHECKING

from sqlalchemy.exc import OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from starpulse.board.model.board_feed import BoardFeed
from starpulse.event_log.log.events import STREAM
from starpulse.event_log.readmodel.machine.fold import event_of
from starpulse.event_log.readmodel.read_model import ReadModel
from starpulse.event_log.wakes.wake import StopEvent

if TYPE_CHECKING:
    from starpulse.event_log.log.event_log import Entry, EventLog

SESSION_MACHINE = "harness"
"""The machine a harness session's turns move (`harness.model.harness`): a row of it redraws its task's activity."""


class MachineDeltas:
    """Publishes the row each new machine event placed as a `move` delta, and a session row's task again with its
    holder's activity (`BoardFeed.turned`); the reader starts at the newest event, so a page that connects reads the rows
    it needs from its snapshot, never from a replay of the stream."""

    def __init__(self, feed: BoardFeed, model: ReadModel, log: EventLog) -> None:
        self._feed = feed
        self._model = model
        self._reader = log.read("machine-deltas", [STREAM], live=True)
        feed.follow_machines()  # after the reader starts, so no row held misses the event that changes it

    def publish_changes(self) -> int:
        """Publish what the events that have arrived placed, oldest first; the number published."""
        published: list[bool] = []
        self._reader.catch_up(lambda entry: published.append(self._publish(entry)))
        return sum(published)

    def follow(self, stop: StopEvent) -> threading.Thread:
        """Publish each event's row as it arrives, on a thread, until `stop`."""
        thread = threading.Thread(
            target=self._reader.run,
            args=(self._publish, stop, (OperationalError, PoolTimeoutError)),
            name="machine-deltas",
            daemon=True,
        )
        thread.start()
        return thread

    def _publish(self, entry: Entry) -> bool:
        if (event := event_of(entry.fields)) is None or (task_id := event.task or event.run) is None:
            return False
        task = self._model.machine_task(event.machine, task_id)
        self._feed.hold_machine_row(event.machine, task_id, task)
        # An event that placed nothing, or one a later event's row already covers, has no move of its own to publish.
        if task is None or (task["trail"][-1]["event"], task["trail"][-1]["at"]) != (event.event, event.time):
            return False
        self._feed.publish_move(event.machine, task)
        if event.machine == SESSION_MACHINE:
            self._feed.turned(task["id"])
        return True
