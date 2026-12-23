"""An in-memory `Bucket`: a watch is handed each change as it is put, on the putting thread."""

import threading
import time
import weakref
from collections.abc import Callable, Collection

from starpulse.contracts.bucket import Changes, Stop


def matches(keys: str, key: str) -> bool:
    """Whether the subject filter `keys` (`*` one token, a last `>` one or more) matches `key`."""
    wanted, given = keys.split("."), key.split(".")
    for at, token in enumerate(wanted):
        if token == ">":
            return len(given) > at
        if at >= len(given) or token not in ("*", given[at]):
            return False
    return len(given) == len(wanted)


class FakeBucket:
    def __init__(self) -> None:
        self.kept: dict[str, bytes] = {}
        self.written: dict[str, float] = {}
        self._writes = 0
        self._numbered: dict[str, int] = {}  # each key's last write, as `position` counts them
        self._watchers: list[tuple[str, Callable[[Changes], None]]] = []

    def position(self) -> int:
        return self._writes

    def put(self, key: str, value: bytes) -> None:
        self.kept[key] = value
        self.written[key] = time.time()
        self._writes += 1
        self._numbered[key] = self._writes
        self._tell({key: value})

    def get(self, key: str) -> bytes | None:
        return self.kept.get(key)

    def delete(self, key: str) -> None:
        self.kept.pop(key, None)
        self._writes += 1
        self._tell({key: None})

    def swap(self, key: str, change: Callable[[bytes | None], bytes | None]) -> None:
        held = self.kept.get(key)
        value = change(held)
        if value is not None:
            self.put(key, value)
        elif held is not None:
            self.delete(key)

    def close(self) -> None:
        pass

    def entries(self, keys: str = ">", since: float | None = None) -> dict[str, bytes]:
        return {
            key: value
            for key, value in self.kept.copy().items()  # another thread may put while this reads
            if matches(keys, key) and (since is None or self.written.get(key, 0.0) >= since)
        }

    def watch(
        self,
        handle: Callable[[Changes], None],
        stop: Stop,
        keys: str = ">",
        after: int | None = None,
        held: Collection[str] = (),
    ) -> None:
        # Registered before the read, so no write is missed; one made before the kept entries are handed waits for them.
        waiting: list[Changes] | None = []
        lock = threading.Lock()

        def change(changes: Changes) -> None:
            with lock:
                if waiting is not None:
                    waiting.append(changes)
                    return
            handle(changes)

        watcher = (keys, change)
        self._watchers.append(watcher)
        stop.listen(lambda: watcher in self._watchers and self._watchers.remove(watcher))
        first: dict[str, bytes | None] = dict(self.entries(keys))
        if after is not None:
            first = {key: value for key, value in first.items() if self._numbered.get(key, 0) > after}
        handle(first | {key: None for key in held if key not in self.kept})
        while True:
            with lock:
                if not waiting:
                    waiting = None
                    return
                late = waiting.pop(0)
            handle(late)

    def _tell(self, changes: Changes) -> None:
        for keys, handle in list(self._watchers):
            if mine := {key: value for key, value in changes.items() if matches(keys, key)}:
                handle(mine)


_BUCKETS: weakref.WeakKeyDictionary[object, FakeBucket] = weakref.WeakKeyDictionary()


def state_of(log: object) -> FakeBucket:
    """The `state` bucket of the process `log` stands for: one per log, so each part a test wires over one log shares it."""
    return _BUCKETS.setdefault(log, FakeBucket())
