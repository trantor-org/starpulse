"""The buckets the workers keep their state in, and the port they keep it through: one JetStream key-value bucket.

It imports no context, so a context of any tier types its keys against the port.
"""

from collections.abc import Callable, Collection, Mapping
from typing import Protocol

__all__ = [
    "GITHUB",
    "GITHUB_READS",
    "LATEST",
    "LATEST_TTL_S",
    "LEDGERS",
    "LEDGERS_TTL_S",
    "SAVED",
    "SAVED_TTL_S",
    "STATE",
    "Bucket",
    "Changes",
    "Stop",
]

#: The bucket holding the state workers keep: `pulls.<task>`, `pulls.answers` and `errors.<instance>`, and the scheduler's,
#: the task actor's and every other worker's state (`kept`), none of it under `pulls.` or `errors.`.
STATE = "state"
#: The bucket holding the `repo.number` key of each pull request save; a key expires after `SAVED_TTL_S`.
SAVED = "saved"
SAVED_TTL_S = 3600.0
#: The bucket holding each session's ledger under `harness.session`; a key expires `LEDGERS_TTL_S` after its last put, so a
#: session resumed within that time finds the ledger it ended with.
LEDGERS = "ledgers"
LEDGERS_TTL_S = 30 * 24 * 3600.0

#: The bucket holding each latest-value machine row (`event_log.latest`) under `<machine>.<task>`: the harness session's, rewritten on
#: each of its events. A key expires `LATEST_TTL_S` after its last put, as the retention prune drops a finished task's rows.
LATEST = "latest"
LATEST_TTL_S = 30 * 24 * 3600.0

#: The bucket holding the GitHub adapter's cursors: `redelivery`, the start of the last finished redelivery pass.
GITHUB = "github"
#: The bucket holding the GitHub reads' cursors and ETags, and each base's required contexts, as JSON under the name's key.
GITHUB_READS = "github-reads"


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
