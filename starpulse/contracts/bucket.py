"""The port a worker keeps its state through and a reader watches it by: one JetStream key-value bucket.

It imports no context, so a context of any tier types its keys against it; `starpulse.event_log.bucket` names the buckets.
"""

from collections.abc import Callable, Collection, Mapping
from typing import Protocol

__all__ = ["Bucket", "Changes", "Stop"]


class Stop(Protocol):
    """The stop a watch runs until (`event_log.wake.StopEvent`): it calls each listener when set."""

    def is_set(self) -> bool: ...

    def listen(self, callback: Callable[[], None]) -> None: ...


#: One change set: each key a watch saw change, to its new value, or None when the key was deleted.
Changes = Mapping[str, bytes | None]


class Bucket(Protocol):
    def put(self, key: str, value: bytes) -> None:
        """Keep `value` under `key`. Raises `stream.Unavailable` when the server did not take it; the caller puts it again."""
        ...

    def get(self, key: str) -> bytes | None:
        """The value under `key`, or None when it was never put, was deleted or has expired. Raises `stream.Unavailable`."""
        ...

    def delete(self, key: str) -> None: ...

    def close(self) -> None: ...

    def swap(self, key: str, change: Callable[[bytes | None], bytes | None]) -> None:
        """Replace the value under `key` with `change` of it (None when there is none), deleting it when `change` returns
        None. A write by another process between the read and the write runs `change` again on that one, so no write is
        lost. Raises `stream.Unavailable`."""
        ...

    def entries(self, keys: str = ">", since: float | None = None) -> dict[str, bytes]:
        """Every key the bucket holds now that `keys` (a subject filter: `name.>`, a key) matches, to its value; with
        `since` (epoch seconds), only a key last written at or after it, which the server finds without reading the rest."""
        ...

    def position(self) -> int:
        """The number of the last write the bucket took: what a later `watch` names as `after`."""
        ...

    def watch(
        self,
        handle: Callable[[Changes], None],
        stop: Stop,
        keys: str = ">",
        after: int | None = None,
        held: Collection[str] = (),
    ) -> None:
        """Hand `handle` the entries `keys` matches as one change set, then each later change of them as its own, until
        `stop`. A watch that loses the server starts again, so `handle` gets those entries again as a whole. With `after`,
        a `position`, the caller already holds them as they were then, the keys `held`: the first set is only what was
        written after it."""
        ...
