"""Whether a harness session runs: the harness adapter's answer, never a read of a process or a transcript by the core."""

from typing import Protocol


class SessionIdentity(Protocol):
    def live(self, session: str) -> bool:
        """Whether the harness confirms the session `session` names is running."""
        ...

    def running(self) -> set[str]:
        """Every id the harness's running sessions go by."""
        ...
