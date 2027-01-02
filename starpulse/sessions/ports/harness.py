"""What StarPulse's runtime, scheduler and views ask of the harness a session runs in: the configured adapter answers, never a read of its files by the core."""

import math
import subprocess
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from starpulse.contracts.values.store_values import Ability
from starpulse.sessions.ports.multiplexer import (
    NO_REACH,
    Multiplexer,
    MultiplexerError,
    SessionReach,
)
from starpulse.sessions.ports.notify import Line, Notifier, Registration

if TYPE_CHECKING:  # annotation only: an edit to the identity port reaches no importer of this one
    from starpulse.sessions.ports.identity import SessionIdentity


#: The ability each policy action on a session needs of its harness; an action not listed needs none. An action needing
#: an ability its harness lacks fails.
ACTION_ABILITIES: Mapping[str, Ability] = {
    "launch": Ability.LAUNCH,
    "send_message": Ability.PUSH,
    "freeze": Ability.FREEZE,
    "thaw": Ability.FREEZE,
    "stop": Ability.STOP,
}


@dataclass(frozen=True)
class Account:
    """One of a harness's accounts: `env` is what a session's process takes to run on it, `usage_meter` the usage it
    shares; the rest is how its `adapter` reaches its machine."""

    harness: str
    name: str
    env: Mapping[str, str]
    adapter: str | None = None
    socket_path: str = ""
    ssh_host: str = ""
    ssh_user: str = ""
    ssh_port: int | None = None
    ssh_key: str = ""
    known_hosts: str = ""
    usage_meter: str = ""
    session_limit: int | None = None
    starpulse_url: str = ""
    project_dir: str = ""

    @property
    def meter(self) -> str:
        """What this account's posted usage is kept under: its `usage_meter`, which others may name, else its own."""
        return f"meter/{self.usage_meter}" if self.usage_meter else f"account/{self.harness}/{self.name}"


#: The account a session runs on and its adapter; None where the account names none.
type Reach = Callable[[str], tuple[Account, Multiplexer] | None]


def NO_MACHINE(session: str) -> None:
    """The `Reach` of a config whose accounts name no adapter."""
    return None


#: A meter's posted usage: each window's or pool's `used_percentage` and `resets_at` epoch.
Windows = Mapping[str, Mapping[str, float]]

#: The used percentage of a window or pool at which it takes no session until it resets.
FULL_AT = 99.0


def unreset(windows: Windows, now: float) -> Windows:
    """The windows of a meter's posted usage that have not yet reset."""
    return {name: each for name, each in windows.items() if each["resets_at"] > now}


@dataclass(frozen=True)
class AccountUsage:
    """What a harness reports of an account's usage; an account it reports nothing of reads as unused."""

    #: The used percentage of the account's fullest window.
    used: float = 0.0
    #: Whether the account takes no session until a window resets.
    full: bool = False
    #: When its weekly window resets, or the pool a start draws on, as an epoch.
    resets: float = math.inf
    #: The full pool the start's model draws on, "" for none: unlike a full window, no setting lets it take a session.
    pool: str = ""


@dataclass(frozen=True)
class DetectedModel:
    """A model a harness's own program lists."""

    name: str
    """The name a person reads."""
    model: str
    """The id the harness takes for it; where it has an id per effort, the one that names no effort in particular."""
    models: Mapping[str, str] = field(default_factory=dict)
    """Its id for each effort, empty where the harness takes effort apart from the id."""


class ModelsUnreadError(Exception):
    """A harness's models could not be read; the message says why."""


def why_unlisted(done: subprocess.CompletedProcess[str]) -> str:
    """Why the program that ran as `done` listed no model: what it wrote to standard error, else the first line it
    printed, the other way round where it exited 0; else its exit code."""
    errors = done.stderr.strip()
    printed = next((line.strip() for line in done.stdout.splitlines() if line.strip()), "")
    if done.returncode:
        return (errors or printed)[:200] or f"exit {done.returncode}"
    return (printed or errors)[:200] or "nothing"


@dataclass(frozen=True)
class Detected:
    """A harness's models as last read: `models`, or `unread` saying why there are none."""

    models: tuple[DetectedModel, ...] = ()
    unread: str | None = None


@dataclass(frozen=True)
class RunningSession:
    """The running process of a session: its local id, pid and working directory. Whether its turn runs is what its hooks
    say. One only its account's adapter reaches has pid 0 and no directory."""

    session: str
    pid: int
    cwd: str
    config_dir: str | None = None
    """The settings folder it registered from, empty for the default one; None when it said none."""


class SessionRestarts(Protocol):
    """What a restart of a held session asks of the host it runs on."""

    def running(self, holder: str, continuation: str) -> RunningSession | None:
        """The running process of the conversation a task's holder names: the holder's own, else its `continuation`'s,
        the id a branch or resume gave it; None when neither runs."""
        ...

    def stopped(self, holder: str, continuation: str) -> str:
        """The id of the conversation a task's holder names when its user's last action was to stop it, so a message
        from a program leaves it stopped; empty otherwise, or where no prompt of the user's can be submitted to it."""
        ...

    def interrupted_at(self, session: RunningSession) -> float | None:
        """When its user interrupted `session`, if they have written nothing since; None otherwise."""
        ...

    def stop(self, session: RunningSession, *, replaced: bool = False) -> None:
        """End `session`'s process; `SessionRefused` when it stays."""
        ...

    def resume(self, session: RunningSession, prompt: str) -> bool | None:
        """Resume `session` under its own id with `prompt`; False when it did not resume, None when the resume was still
        under way at its time limit, so the session may yet come up."""
        ...


class SessionHarness(Protocol):
    name: str
    abilities: tuple[Ability, ...]
    """What this harness can do, in the order the session read lists them."""
    reports_open: bool
    """Whether a session `launch` starts says itself that it opened; the built-in starter records it where not."""
    has_inbox: bool
    """Whether a running session takes messages in an inbox. One of a harness with none is told in its hooks' answers
    while its turn runs, and by reopening it between turns."""
    saved_after_launch: bool
    """Whether a session `launch` starts can be reopened only once `conversation` finds it, rather than at once."""
    start_message_limit: int
    """The most bytes `launch` hands a new session as its first message; a task's brief that does not fit is left out."""
    transcripts: Path
    """The directory the harness writes each session's transcript under."""
    skills_dir: str
    """Where the harness discovers skills, relative to a project or the home directory."""

    def account_usage(self, account: Account, usage: Mapping[str, Windows], model: str | None = None) -> AccountUsage:
        """`account`'s usage by `usage`, each meter's posted windows, for a session on `model`, None where none is named;
        a harness that reports no room reads each as unused."""
        ...

    def identity(self) -> SessionIdentity:
        """How this harness tells one session from another."""
        ...

    def new_session(self, run: Callable[..., Any], cwd: Path) -> str:
        """The id of a session to launch in `cwd`; `run` runs the harness's command where the harness mints it."""
        ...

    def models(self, run: Callable[..., Any], cwd: Path) -> Sequence[DetectedModel]:
        """The models the harness's program lists, each once; `run` runs that program. `ModelsUnreadError` when what it
        answers holds no list."""
        ...

    def login(self, run: Callable[..., Any], cwd: Path) -> str | None:
        """Which login the harness says it is signed in with, equal only for the same one, "" when it says none and None
        when it says it is signed out; `run` runs the harness's own command, and no credential is read here."""
        ...

    def worktree_remove(self, session: str) -> list[str]:
        """The command that removes the worktree `session` was launched with, or [] where the harness has none."""
        ...

    def worktree_folder(self, folder: Path, worktree: str, run: Callable[..., Any]) -> Path | None:
        """The folder the harness makes for its own worktree named `worktree` from `folder`, None where it is not known
        before the session opens; `run` runs a command on the machine that holds `folder`."""
        ...

    def launch(
        self,
        task: str,
        verb: str,
        agent: tuple[str, str | None] | None,
        session: str,
        server: str,
        hold: Callable[[str], None],
        worktree: str = "",
        text: str = "",
        quiet: bool = False,
    ) -> list[str]:
        """The command that starts `task`'s session under the id `session` that `new_session` answered, `agent` the
        harness's `(model, effort)`. The session is handed the one line `verb task`, then `text`: a harness with an inbox
        gives `hold` the line, which StarPulse writes there once the session registers it. `server` is StarPulse's
        address as the session's machine reaches it, for a harness that takes its hooks and tool server on the command.
        A `worktree` named starts it in the harness's own worktree of that name. A `quiet` one is handed neither the
        line nor `text`: it opens with nothing to read."""
        ...

    def conversation(self, session: str, run: Callable[..., Any], cwd: Path) -> Path | None:
        """The folder the ended conversation `session` can be reopened in, None when it cannot be; `run` runs a command
        from `cwd` on the session's machine, in its account's environment."""
        ...

    def reopen(
        self,
        session: str,
        server: str,
        prompt: str = "",
        agent: tuple[str, str | None] | None = None,
    ) -> list[str] | None:
        """The command that reopens the ended conversation `session`. `server` is as `launch` takes it. A `prompt` is
        submitted as its user's own, and `agent` is as `launch` takes it. None where the harness reopens none."""
        ...

    def command_prompt(self, command: Sequence[str]) -> str:
        """The prompt that `command`, one of `launch` or `reopen`, submits, which its session's hook reports as any
        other; empty where the transcript says who typed a prompt."""
        ...

    def last_message(
        self,
        session: str,
        reach: Reach = NO_MACHINE,
        turn: str = "",
        redraw: Callable[[], object] = lambda: None,
    ) -> dict[str, str]:
        """`{"last_message", "last_message_at"}` of the newest message `session`'s transcript holds; empty for none.
        Where `reach` finds the session's machine, the transcript is read there without the caller waiting: the answer
        is the message last read, once for each `turn` and again after a while, and `redraw` is called when a read
        finds another."""
        ...

    def background_active_at(self, assignee: str, reach: Reach = NO_MACHINE) -> float | None:
        """When the background command the session holding a task runs last wrote its output; None when it runs none.
        The transcript is read where `reach` finds the session's machine, else on this disk."""
        ...

    def helper_over(self, session: str, helper: str, since: float, reach: Reach = NO_MACHINE) -> bool:
        """Whether the `helper` that `session` launched in the background at `since` has ended; asked only of a harness
        whose turn end names no background work. A session with no transcript on this disk is read where `reach` finds
        its machine."""
        ...

    def last_turns(self, asked: Sequence[tuple[str, float]], now: float) -> list[str | None]:
        """The `last_turn_at` each asked session's transcript says, whether or not it runs; None when it says none.
        Each is a session and the moment since which a transcript it lacks is known to be missing."""
        ...

    def transcript_written(self, session: str, reach: Reach = NO_MACHINE, since: float | None = None) -> float | None:
        """When the session's transcript was last written, on the machine `reach` finds for it, never later than it was;
        None for no session or no transcript, and for a machine that is not reached; `MultiplexerError` when that machine
        cannot be read. An answer may be one read a moment ago: with `since`, for a caller that waits for a write from
        then on, one that shows none is read again."""
        ...

    def turn_over(self, session: str, reach: Reach = NO_MACHINE) -> bool | None:
        """Whether `session`'s last turn has ended, for a harness whose running session takes no message, so it is told
        between turns by reopening it; None for a harness that takes them. A session with no transcript on this disk is
        read where `reach` finds its machine; one that cannot be read has not ended."""
        ...

    def user_stopped_through(
        self,
        session: str,
        route: Multiplexer,
        env: Mapping[str, str],
        *,
        spare_jobs: bool = False,
    ) -> float | None:
        """When the user stopped the session, if that was their last action in it, as the machine `route` reaches says
        it, for an account opened with `env`; None otherwise, or where the harness records no stop. `MultiplexerError`
        when that machine cannot be read. With `spare_jobs`, None too while its running process has a background
        command, which closing the session would end."""
        ...

    def user_wrote_at(self, session: str, since: float) -> float | None:
        """When the user last typed a message in the session, None when not after `since` or the harness does not say."""
        ...

    def user_wrote_through(
        self, session: str, route: Multiplexer, env: Mapping[str, str], *, since: float
    ) -> float | None:
        """`user_wrote_at` as the account's machine, reached by `route`, says. Raises `MultiplexerError` when it cannot
        be read."""
        ...

    def owner(
        self,
        session: str,
        accounts: Sequence[Account],
        route_of: Callable[[Account], Multiplexer | None],
    ) -> Account | None:
        """Which of `accounts` the ended conversation `session` belongs to, as their machines say, each reached by
        `route_of`; None where none says, `StartFailedError` when it belongs to none of them, and `MultiplexerError`
        when a machine that could say cannot be read."""
        ...

    def local_id(self, session: str) -> str:
        """`session` when it can be an id of this harness's, else empty."""
        ...

    def runs(self, session: str) -> bool:
        """Whether the harness lists `session` as running on this machine; one it cannot answer for counts as running.
        False where the harness lists none."""
        ...

    def processes(self, fresh: bool = False) -> Mapping[int, str] | None:
        """Each process the harness lists on this machine, to its session, with `fresh` as it lists them now; None when
        it does not say."""
        ...

    def listed_through(self, route: Multiplexer, env: Mapping[str, str]) -> Mapping[int, str] | None:
        """`processes` of the machine `route` reaches, as listed now, for an account opened with `env`; None when it
        does not say."""
        ...

    def runs_through(self, session: str, route: Multiplexer, env: Mapping[str, str]) -> bool:
        """`runs` on the machine `route` reaches, for an account opened with `env`; one it cannot answer for counts as
        running."""
        ...

    def named(self, session: str) -> str:
        """The name the harness lists the running `session` under, which may be a minute old; empty for none."""
        ...

    def running_session(self, holder: str) -> RunningSession | None:
        """`holder`'s running process, as the harness lists it on this machine; None when it lists none."""
        ...

    def stop(self, running: RunningSession) -> None:
        """End `running`'s process and wait for it to exit; `SessionRefused` when it stays."""
        ...

    def freeze_through(self, task: str, sessions: Sequence[str], route: Multiplexer) -> None:
        """Halt the session whose ids are `sessions`, and the commands it runs, in place on the machine `route` reaches,
        held for `task`; `OSError` where it cannot."""
        ...

    def thaw_through(self, task: str, route: Multiplexer) -> None:
        """Let go of every process `freeze_through` halted for `task` on the machine `route` reaches."""
        ...

    def notifier(
        self,
        delivered: Callable[[str, Sequence[Line]], None],
        refresh: Callable[[Registration], bool] | None = None,
        *,
        reopen: Callable[[Registration, str], bool] | None = None,
        routes: SessionReach = NO_REACH,
        agent: Callable[[str], tuple[str, str | None] | None] = lambda session: None,
        reach: Reach = NO_MACHINE,
    ) -> Notifier:
        """The notifier that posts to a live session's inbox, else wakes it through `reopen`; `delivered` hears each
        delivery. `refresh` runs before a post to a live session and says whether it replaced the session's process.
        `routes` reaches each session on its account's machine. `agent` answers the `(model, effort)` a session's
        resume runs on, for a harness whose notifier resumes it itself. A session not running here is looked for on the
        machine `reach` finds for it before it is resumed."""
        ...

    def refresh_with(
        self,
        since: Callable[[], float | None],
        task_of: Callable[[str], str | None],
        restart: Callable[[str, str], bool] | None,
        listening: Callable[[str], bool],
    ) -> Callable[[Registration], bool] | None:
        """The `refresh` of a notifier: it calls `restart` with the session's task to restart a live session whose process started before `since()`, the time the MCP tool set last changed, unless
        `listening` says the session was told of the change on its open listen stream; None when the harness cannot tell a
        process's start, or `restart` is None."""
        ...


def without_inbox(harnesses: Mapping[str, SessionHarness]) -> tuple[str, ...]:
    """The names of those of `harnesses` whose running session takes no message in an inbox."""
    return tuple(name for name, harness in harnesses.items() if not harness.has_inbox)


def written_or_none(harness: SessionHarness, session: str, reach: Reach, since: float | None = None) -> float | None:
    """`transcript_written`, None too for a machine that cannot be read, for a caller to whom that is nothing written."""
    with suppress(MultiplexerError):
        return harness.transcript_written(session, reach, since)
    return None


class _RunsThrough(Protocol):
    def runs_through(self, session: str, route: Multiplexer, env: Mapping[str, str]) -> bool: ...


def runs_on_machine(harness: _RunsThrough, session: str, reach: Reach) -> bool:
    """Whether `session` runs on the machine `reach` finds for it; one whose machine cannot be read counts as running."""
    try:
        if not (machine := reach(session)):
            return False
    except MultiplexerError:
        return True
    account, route = machine
    return harness.runs_through(session, route, account.env)
