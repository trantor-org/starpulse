"""The port the redelivery keeps its pass cursor through: a key-value bucket, which the `github` NATS bucket satisfies."""

from typing import Protocol

__all__ = ["PassCursor"]


class PassCursor(Protocol):
    def put(self, key: str, value: bytes) -> None:
        """Keep `value` under `key`; the caller puts it again when the server did not take it."""
        ...

    def entries(self) -> dict[str, bytes]:
        """Every key held now, to its value."""
        ...
