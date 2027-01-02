"""How StarPulse reaches an account's machine: the port each multiplexer adapter meets.

Every adapter starts a command under a name, tells whether it still runs, closes it and runs a command there. Passing
input to a command is an extra: an adapter declares it with `takes_input`, and one without it refuses the input.
"""

from collections.abc import Callable, Collection, Generator, Sequence
from contextlib import AbstractContextManager, contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Protocol, runtime_checkable

from starpulse.event_log.wakes.wake import StopEvent

if TYPE_CHECKING:  # annotation only: the harness port imports this one
    from starpulse.sessions.ports.harness import Account

#: The task and the reason of the calls made here, each empty where none is named (`called_for`).
CALLED_FOR: ContextVar[tuple[str, str]] = ContextVar("multiplexer_called_for", default=("", ""))


@contextmanager
def called_for(task: str, reason: str) -> Generator[None]:
    """Name `task` and `reason` as what the calls made inside are for, which an adapter that records its calls keeps."""
    token = CALLED_FOR.set((task, reason))
    try:
        yield
    finally:
        CALLED_FOR.reset(token)


class MultiplexerError(Exception):
    """An adapter could not do what was asked; its message is the route's reason."""


class Unreachable(MultiplexerError):
    """The session cannot be reached, and asking again answers the same."""


class AccountUntold(Unreachable):
    """What the session said, its row and settings do not tell its account."""


class FolderGone(Unreachable):
    """The folder the session's conversation reopens in is not on its account's machine."""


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

    def ended(self, name: str, stop: StopEvent) -> bool:
        """Block until the machine says `name`'s command ended, however it did, and answer True; at once for one that is
        not running. False once `stop` is set, and at once from an adapter whose machine tells of no end: `running`
        answers there."""
        ...

    def close(self, name: str) -> None:
        """End `name`'s command; one that is not running is left as it is."""
        ...

    def reached(self, address: str) -> str:
        """The address a session on this machine reaches StarPulse's `address` at."""
        ...

    def run(
        self, command: Sequence[str], cwd: PurePosixPath, stdin: str | None = None, timeout: float | None = None
    ) -> Completed:
        """Run `command` in `cwd` to its end; a non-zero exit is an answer, not a failure. An adapter returns at least
        8 MiB of output whole and raises past what it keeps. One still running after `timeout` seconds raises, and what
        it started may run on."""
        ...


@runtime_checkable
class _NamesProject(Protocol):
    project_dir: str


def project_on(route: Multiplexer, default: Path) -> Path:
    """Where the project is on `route`'s machine: the folder its account names, else `default`."""
    return Path(route.project_dir) if isinstance(route, _NamesProject) and route.project_dir else default


def _reaching_none(session: str, config_dir: str | None = None) -> Multiplexer:
    raise MultiplexerError("no account names a multiplexer adapter")


def _asking_none(session: str) -> None:
    return None


def _finding_none(session: str, config_dir: str | None = None) -> None:
    return None


def _starting_none(session: str, command: Sequence[str], cwd: PurePosixPath) -> bool:
    return False


def _closing_none(session: str) -> None:
    return None


def _reopening_none(session: str) -> AbstractContextManager[None]:
    return nullcontext()


@dataclass(frozen=True)
class SessionReach:
    """What reaches each session on its account's machine; by default no session is reached."""

    #: The adapter a session's machine is reached through, by its id and the harness's settings folder it says it runs
    #: under; `MultiplexerError` says why nothing reaches it.
    of: Callable[[str, str | None], Multiplexer] = _reaching_none
    #: The account and adapter of the machine `of` reaches a session through, for a read of its files there; None where
    #: none reaches it.
    machine: Callable[[str, str | None], tuple[Account, Multiplexer] | None] = _finding_none
    #: Whether a session an adapter opened still runs, None for one opened through none.
    running: Callable[[str], bool | None] = _asking_none
    #: Starts `command` in `cwd` on the machine of a session `of` reaches, under the session's name and with its
    #: account's variables; False where this server starts none.
    start: Callable[[str, Sequence[str], PurePosixPath], bool] = _starting_none
    #: Closes the command of a session `start` starts, for it to be started again under the same name; nothing where this
    #: server starts none.
    close: Callable[[str], None] = _closing_none
    #: Held around a `close` and the `start` that reopens the session, so that close is not read as its end.
    reopening: Callable[[str], AbstractContextManager[None]] = _reopening_none
    #: Whether the account a session `start` starts has usage left for it to be resumed on.
    usable: Callable[[str], bool] = lambda session: True
    #: Those of many sessions, each paired with its `config_dir`, that `of` reaches, told in one read; None where each
    #: is asked of `of`.
    among: Callable[[Collection[tuple[str, str | None]]], set[tuple[str, str | None]]] | None = None

    def reaches(self, session: str, config_dir: str | None) -> bool:
        """Whether an adapter reaches the machine of `session`; `config_dir` is as `of` takes it."""
        try:
            self.of(session, config_dir)
        except MultiplexerError:
            return False
        return True

    def reaches_among(self, sessions: Collection[tuple[str, str | None]]) -> set[tuple[str, str | None]]:
        """Those of `sessions`, each paired with its `config_dir`, that `reaches`."""
        if self.among is not None:
            return self.among(sessions)
        return {pair for pair in sessions if self.reaches(*pair)}

    def runs(self, session: str, here: Callable[[str], bool]) -> bool:
        """Whether `session` runs: as its adapter says, else, for one opened through none, as `here` says."""
        up = self.running(session)
        return here(session) if up is None else up


NO_REACH = SessionReach()
