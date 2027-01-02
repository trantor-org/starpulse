"""The Board's live changes as three calls: the writer saves each card change it folds, and a page or subscription attaches
at a stream position. `BoardChanges` (the bridge) keeps them on a JetStream stream; `MemoryChanges` keeps them in a list, for
a process that has no server.
"""

import json
import queue
import threading
from collections.abc import Callable, Sequence
from typing import Protocol

#: The changes kept behind the newest, so a page that read the board a moment ago still replays what followed.
KEEP = 500

Change = tuple[str, dict]
#: The kinds of change that name a Task, each carrying it as a list shows it (`listed`), None for a Task with no row.
TASK_CHANGES = ("task", "move")


class Outdated(Exception):
    """A Task change stored by a writer older than its reader, which the reader cannot send."""


def outdated(kind: str, data: dict) -> bool:
    """Whether `data` is a Task change with no `listed`, or one that lacks a card or filter field added since."""
    if kind not in TASK_CHANGES:
        return False
    if "listed" not in data:
        return True
    listed = data["listed"]
    return listed is not None and ("keyNumber" not in listed["card"] or "states" not in listed)


#: What `attach` answers: the changes after the position, the queue of each one after those (a `None` on it: the
#: connection was lost), and the call that ends it.
Attached = tuple[list[Change], "queue.Queue", Callable[[], None]]


class Changes(Protocol):
    def save(self, changes: Sequence[Change]) -> int: ...

    def head(self) -> int: ...

    def attach(self, after: int) -> Attached | None: ...


class MemoryChanges:
    """`BoardChanges` over a list in this process, for a Board that runs without a server."""

    def __init__(self, keep: int = KEEP) -> None:
        self._keep, self._lock = keep, threading.Lock()
        self._held: list[tuple[int, Change]] = []
        self._head = 0
        self._open: list[queue.Queue] = []

    def save(self, changes: Sequence[Change]) -> int:
        with self._lock:
            for kind, data in changes:
                change = (kind, json.loads(json.dumps(data)))  # as the stream carries it
                self._head += 1
                self._held.append((self._head, change))
                for stream in self._open:
                    stream.put(change)
            del self._held[: -self._keep]
            return self._head

    def head(self) -> int:
        with self._lock:
            return self._head

    def attach(self, after: int) -> Attached | None:
        with self._lock:
            first = self._held[0][0] if self._held else self._head + 1
            if after > self._head or after + 1 < first:
                return None
            stream: queue.Queue = queue.Queue()
            self._open.append(stream)
            return [change for seq, change in self._held if seq > after], stream, lambda: self._close(stream)

    def _close(self, stream: queue.Queue) -> None:
        with self._lock:
            self._open.remove(stream)
