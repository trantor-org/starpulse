"""The Board's live changes as the API worker serves them: the position a read is made at, the changes after a position,
and the queue of each stream open. The Board writer publishes the changes (`bridge.board_changes`); nothing here reads
the store."""

import queue
import threading
import time
from collections.abc import Callable

from starpulse.event_log.readmodel.changes import Change, Changes


class Snapshots:
    def __init__(self, changes: Changes) -> None:
        self._changes = changes
        #: Whether the writer beside this feed has folded what the feed published, within the seconds given; true when
        #: another process writes the snapshot.
        self.folded: Callable[[float], bool] = lambda _timeout: True
        self._lock = threading.Lock()
        #: The queue of each stream open, and the call that ends its attachment.
        self._streams: dict[queue.Queue, Callable[[], None]] = {}
        #: The threads that follow the log until it stops, for an owner that closes the log to join first.
        self.readers: list[threading.Thread] = []

    def position(self) -> int:
        """The stream position of the newest change: a read made after this call reflects every change up to it."""
        return self._changes.head()

    def watch_from(self, seq: int) -> tuple[list[Change], queue.Queue] | None:
        """The changes after `seq`, and the queue of every change after those; None when the stream no longer holds them
        all, and the caller reads the tasks table again."""
        if (attached := self._changes.attach(seq)) is None:
            return None
        missed, stream, close = attached
        with self._lock:
            self._streams[stream] = close
        return missed, stream

    def unsubscribe(self, stream: queue.Queue) -> None:
        """Detach `stream` and end its reader's wait: a frame still being made on an abandoned thread is blocked on the
        next change, and would hold that thread until the next ping."""
        with self._lock:
            close = self._streams.pop(stream)
        close()
        stream.put(None)  # after the close, so no change follows the end

    def announce(self, kind: str, data: dict, wait_s: float = 1.0) -> None:
        """Give every open stream one event outside the Board's changes, and wait up to `wait_s` for each stream to have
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
