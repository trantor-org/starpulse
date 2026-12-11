"""The port the redelivery keeps its pass cursor through: a key-value bucket, which the `github` NATS bucket satisfies."""

from typing import Protocol

from starpulse.github.model.cursor import Cursor

__all__ = ["Cursors", "PassCursor", "Values"]


class PassCursor(Protocol):
    def put(self, key: str, value: bytes) -> None:
        """Keep `value` under `key`; the caller puts it again when the server did not take it."""
        ...

    def entries(self) -> dict[str, bytes]:
        """Every key held now, to its value."""
        ...


class Values(Protocol):
    """The key-value bucket the reads' cursors live in, which the `github-reads` NATS bucket satisfies."""

    def get(self, key: str) -> bytes | None: ...

    def put(self, key: str, value: bytes) -> None: ...


class Cursors(Protocol):
    """The reads' cursor and ETag of each name."""

    def get(self, name: str) -> Cursor | None: ...

    def put(self, name: str, cursor: Cursor) -> None: ...
