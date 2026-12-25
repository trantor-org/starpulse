"""Where a session's terminal opens: the port each terminal adapter meets, apart from the harness that runs in it.

Every adapter starts a command under a name, tells whether it still runs and closes it. Sending text and reading the
screen are extras: an adapter declares one by having its method, and a caller asks with `isinstance`.
"""

from collections.abc import Sequence
from pathlib import Path
from typing import Protocol, runtime_checkable


class Terminal(Protocol):
    """A place a harness's launch command runs."""

    #: Whether it opens a session with nobody sitting at it, so StarPulse may start one by itself.
    automatic: bool
    #: The programs it needs on `PATH`.
    needs: tuple[str, ...]

    def start(self, name: str, command: Sequence[str], cwd: Path) -> None:
        """Run `command` in `cwd` as `name`; a name still running, or a command it cannot run, is refused.

        The refusal is a `StartFailedError`.
        """
        ...

    def running(self, name: str) -> bool:
        """Whether the command started as `name` has not exited."""
        ...

    def close(self, name: str) -> None:
        """End `name`'s command; one that is not running is left as it is."""
        ...


@runtime_checkable
class SendsText(Protocol):
    def send(self, name: str, text: str) -> None:
        """Type `text` into `name`'s terminal and press Enter."""
        ...


@runtime_checkable
class ReadsScreen(Protocol):
    def screen(self, name: str) -> str:
        """The text `name`'s terminal shows now."""
        ...
