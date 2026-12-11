"""The port a worker keeps its state through and a reader watches it by: one JetStream key-value bucket."""

from collections.abc import Callable, Mapping
from typing import Protocol

from starpulse.event_log.wake import StopEvent

#: The bucket holding the state workers keep: `pulls.<task>`, `pulls.answers` and `runs.<instance>`.
STATE = "state"
#: The bucket holding the `repo.number` key of each pull request save; a key expires after `SAVED_TTL_S`.
SAVED = "saved"
SAVED_TTL_S = 3600.0
#: The bucket holding each session's ledger under `harness.session`; a key expires `LEDGERS_TTL_S` after its last put, so a
#: session resumed within that time finds the ledger it ended with.
LEDGERS = "ledgers"
LEDGERS_TTL_S = 30 * 24 * 3600.0

#: The bucket holding the GitHub adapter's cursors: `redelivery`, the start of the last finished redelivery pass.
GITHUB = "github"
#: The bucket holding the GitHub reads' cursors and ETags, and each base's required contexts, as JSON under the name's key.
GITHUB_READS = "github-reads"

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

    def entries(self) -> dict[str, bytes]:
        """Every key the bucket holds now, to its value."""
        ...

    def watch(self, handle: Callable[[Changes], None], stop: StopEvent) -> None:
        """Hand `handle` the bucket's entries as one change set, then each later change as its own, until `stop`. A watch
        that loses the server starts again, so `handle` gets the bucket's entries again as a whole."""
        ...
