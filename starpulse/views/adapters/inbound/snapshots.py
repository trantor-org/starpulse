"""The deltas the Board writer stored: one thread wakes with the event log, reads the rows the writer added, and puts
them on the streams open."""

import logging
import queue
import threading
import time
from collections.abc import Callable

from starpulse.event_log.event_log import EventLog
from starpulse.event_log.readmodel.signals import DELTAS
from starpulse.event_log.readmodel.snapshot_store import SnapshotStore
from starpulse.event_log.wake import StopEvent

logger = logging.getLogger(__name__)


class Snapshots:
    def __init__(self, store: SnapshotStore, log: EventLog, stop: StopEvent) -> None:
        self._store = store
        #: Whether the writer beside this feed has folded what the feed published, within the seconds given; true when
        #: another process writes the snapshot.
        self.caught_up: Callable[[float], bool] = lambda _timeout: True
        self._lock = threading.Lock()
        #: The newest delta put on the streams, and the queue of each stream open.
        self._head = store.head()
        self._streams: list[queue.Queue] = []
        #: The threads that read the log until `stop`, for an owner that closes the log to join first.
        self.readers = [
            threading.Thread(
                target=log.run_on_wake,
                args=(stop, self._advance, "StarPulse: the stored deltas could not be read", DELTAS),
                name="snapshot-deltas",
                daemon=True,
            )
        ]
        self.readers[0].start()

    def _advance(self) -> None:
        with self._lock:
            self._put()

    def _put(self) -> None:
        """Put the deltas the writer stored since the last on every stream open; under `_lock`. A store whose deltas were
        renumbered below this feed's head (a read model rebuilt under a running API) restarts the head at its own, and
        ends every stream open with a `None`: it holds a body the new numbering never reached, so its page reattaches."""
        if not (deltas := self._store.since(self._head)) and (head := self._store.head()) < self._head:
            self._head = head
            for stream in self._streams:
                stream.put(None)
        for seq, kind, data in deltas:
            self._head = seq
            for stream in self._streams:
                stream.put((kind, data))

    def position(self) -> int:
        """The sequence of the newest stored delta: a read made after this call reflects every change up to it."""
        return self._store.head()

    def watch_from(self, seq: int) -> tuple[list[tuple[str, dict]], queue.Queue] | None:
        """The deltas after `seq`, and the queue of every delta after those; None when the store no longer holds them
        all, and the caller reads a fresh snapshot."""
        with self._lock:
            self._put()  # what the thread has not put on the streams yet
            missed = [(kind, data) for number, kind, data in self._store.since(seq) if number <= self._head]
            if seq > self._head or len(missed) != self._head - seq:
                return None
            stream: queue.Queue = queue.Queue()
            self._streams.append(stream)
            return missed, stream

    def unsubscribe(self, stream: queue.Queue) -> None:
        with self._lock:
            self._streams.remove(stream)

    def announce(self, kind: str, data: dict, wait_s: float = 1.0) -> None:
        """Give every open stream one event outside the stored deltas, and wait up to `wait_s` for each stream to have
        written it. A page that connects afterwards never sees it: it is about the process, not the Board.

        A stream marks each item it took off its queue with `task_done`; the wait is for those marks.
        """
        with self._lock:
            streams = list(self._streams)
        for stream in streams:
            stream.put((kind, data))
        deadline = time.monotonic() + wait_s
        for stream in streams:
            while stream.unfinished_tasks and time.monotonic() < deadline:
                # adr-exempt: pending
                time.sleep(0.005)

    def metrics(self) -> str:
        """`starpulse_snapshot_build_seconds`, the count and total time of the builds so far, as Prometheus text: the API
        builds none, and the series stays so the bench and its dashboards read 0."""
        name = "starpulse_snapshot_build_seconds"
        return f"# HELP {name} Seconds spent taking and encoding the snapshot.\n# TYPE {name} summary\n{name}_count 0\n{name}_sum 0\n"
