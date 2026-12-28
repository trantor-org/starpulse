"""How StarPulse reaches an account's machine: the port each multiplexer adapter meets.

Every adapter starts a command under a name, tells whether it still runs, closes it and runs a command there. Passing
input to a command is an extra: an adapter declares it with `takes_input`, and one without it refuses the input.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Protocol


class MultiplexerError(Exception):
    """An adapter could not do what was asked; its message is the route's reason."""


@dataclass(frozen=True)
class Completed:
    """A command that ran to its end."""

    exit_code: int
    #: Standard output and standard error, in the order written.
    output: str


class Multiplexer(Protocol):
    """A machine sessions run on. Every method raises `MultiplexerError` when it cannot do what was asked."""

    #: Whether `run` accepts `stdin`.
    takes_input: bool
    #: The variables a session on this machine is given by the machine, naming its way back to StarPulse.
    exports: frozenset[str]

    def start(self, name: str, command: Sequence[str], cwd: PurePosixPath) -> None:
        """Start `command` in `cwd` as `name`; a name still running is refused."""
        ...

    def running(self, name: str) -> bool:
        """Whether the command started as `name` has not exited."""
        ...

    def close(self, name: str) -> None:
        """End `name`'s command; one that is not running is left as it is."""
        ...

    def reached(self, address: str) -> str:
        """The address a session on this machine reaches StarPulse's `address` at."""
        ...

    def run(self, command: Sequence[str], cwd: PurePosixPath, stdin: str | None = None) -> Completed:
        """Run `command` in `cwd` to its end; a non-zero exit is an answer, not a failure."""
        ...
