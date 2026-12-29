"""What the intake of a harness's telemetry asks of the harness that exports it."""

from collections.abc import Mapping, Sequence
from typing import Any, Protocol

from starpulse.contracts.sessions.signals import Signal


class Telemetry(Protocol):
    def read(self, export: Mapping[str, Any]) -> list[Signal]:
        """The signals of a decoded export; raises for one it cannot read."""
        ...

    def publish(self, found: Sequence[Signal]) -> None:
        """Fold the signals into their sessions' ledgers and count what they took; raises the store's error."""
        ...

    def close(self, harness: str, session: str) -> None:
        """Count the case `session` left open as unfinished; a store that cannot be written is logged, not raised."""
        ...
