"""The port a worker keeps its state through and a reader watches it by: one JetStream key-value bucket."""

from collections.abc import Callable, Mapping
from typing import Protocol

from starpulse.event_log.wake import StopEvent

#: The bucket holding the state workers keep: `pulls.<task>`, `pulls.answers` and `runs.<instance>`.
STATE = "state"
#: The bucket holding the `repo.number` key of each pull request save; a key expires after `SAVED_TTL_S`.
SAVED = "saved"
SAVED_TTL_S = 3600.0

#: One change set: each key a watch saw change, to its new value, or None when the key was deleted.
Changes = Mapping[str, bytes | None]


class Bucket(Protocol):
    def put(self, key: str, value: bytes) -> None:
        """Keep `value` under `key`. Raises `stream.Unavailable` when the server did not take it; the caller puts it again."""
        ...

    def delete(self, key: str) -> None: ...

    def entries(self) -> dict[str, bytes]:
        """Every key the bucket holds now, to its value."""
        ...

    def watch(self, handle: Callable[[Changes], None], stop: StopEvent) -> None:
        """Hand `handle` the bucket's entries as one change set, then each later change as its own, until `stop`. A watch
        that loses the server starts again, so `handle` gets the bucket's entries again as a whole."""
        ...


class Absent:
    """The bucket of an instance with no `[bridge]` server: it holds nothing and keeps no write, so the panels stay empty.

    Another instance's server may hold the configured port, and a bucket that reached it would read and delete that one's keys.
    """

    def put(self, key: str, value: bytes) -> None:
        pass

    def delete(self, key: str) -> None:
        pass

    def entries(self) -> dict[str, bytes]:
        return {}

    def watch(self, handle: Callable[[Changes], None], stop: StopEvent) -> None:
        handle({})
