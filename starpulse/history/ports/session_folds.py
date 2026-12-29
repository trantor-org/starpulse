"""Where a harness's telemetry puts the signals of its sessions."""

from collections.abc import Iterable
from typing import Any, Protocol

from starpulse.contracts.sessions.signals import Signal


class SessionFolds(Protocol):
    def apply(self, found: Iterable[Signal]) -> list[dict[str, Any]]:
        """Fold `found` into the ledger of each session it names; the new steps no Stay takes, as they name no task."""
        ...

    def close(self, harness: str, session: str) -> None:
        """Count the case `session` left open as unfinished."""
        ...
