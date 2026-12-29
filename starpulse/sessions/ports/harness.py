"""What StarPulse's runtime, scheduler and views ask of the harness a session runs in: the configured adapter answers, never a read of its files by the core."""

import math
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from starpulse.contracts.values.store_values import Ability
from starpulse.sessions.ports.multiplexer import THIS_MACHINE, Multiplexer, SessionReach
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
    usage_meter: str = ""
    session_limit: int | None = None
    starpulse_url: str = ""

    @property
    def meter(self) -> str:
        """What this account's posted usage is kept under: its `usage_meter`, which others may name, else its own."""
        return f"meter/{self.usage_meter}" if self.usage_meter else f"account/{self.harness}/{self.name}"


#: A meter's posted usage: each window's `used_percentage` and `resets_at` epoch.
Windows = Mapping[str, Mapping[str, float]]


@dataclass(frozen=True)
class AccountUsage:
    """What a harness reports of an account's usage; an account it reports nothing of reads as unused."""

    #: The used percentage of the account's fullest window.
    used: float = 0.0
    #: Whether the account takes no session until a window resets.
    full: bool = False
    #: When its weekly window resets, as an epoch.
    resets: float = math.inf


@dataclass(frozen=True)
class RunningSession:
    """The running process of a session: its local id, pid, working directory and why it cannot be cut off now, empty
    when it is idle. `since` is when it took that status, never (`inf`) where the host does not say."""

    session: str
    pid: int
    cwd: str
    busy: str
    since: float = math.inf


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

    def stop(self, session: RunningSession) -> None:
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
    transcripts: Path
    """The directory the harness writes each session's transcript under."""
    skills_dir: str
    """Where the harness discovers skills, relative to a project or the home directory."""

    def account_usage(self, account: Account, usage: Mapping[str, Windows]) -> AccountUsage:
        """`account`'s usage by `usage`, each meter's posted windows; a harness that reports no room reads each as
        unused."""
        ...

    def identity(self) -> SessionIdentity:
        """How this harness tells one session from another."""
        ...

    def new_session(self, run: Callable[..., Any], cwd: Path) -> str:
        """The id of a session to launch in `cwd`; `run` runs the harness's command where the harness mints it."""
        ...

    def trust(self, env: Mapping[str, str], folder: Path) -> None:
        """Mark `folder` trusted for the account that `env`, a launch's whole environment on this machine, selects, so
        its session opens on its prompt; `StartFailedError` when it cannot be. Nothing where the harness asks nothing."""
        ...

    def login(self, run: Callable[..., Any], cwd: Path) -> str | None:
        """Which login the harness says it is signed in with, equal only for the same one, "" when it says none and None
        when it says it is signed out; `run` runs the harness's own command, and no credential is read here."""
        ...

    def worktree_remove(self, session: str) -> list[str]:
        """The command that removes the worktree `session` was launched with, or [] where the harness has none."""
        ...

    def launch(
        self,
        task: str,
        verb: str,
        agent: tuple[str, str | None] | None,
        session: str,
        server: str,
        hold: Callable[[str], None] | None = None,
        worktree: str = "",
        text: str = "",
    ) -> list[str]:
        """The command that starts `task`'s session under the id `session` that `new_session` answered, `agent` the
        harness's `(model, effort)`. It hands the session the one line `verb task`, then `text`, through its inbox
        where the harness has one. `server` is StarPulse's address as the session's machine reaches it, for a harness
        that takes its hooks and tool server on the command. With `hold`, the session's machine runs no StarPulse command: a harness with an
        inbox gives `hold` the line, which StarPulse writes there once the session registers it. A `worktree` named
        starts it in the harness's own worktree of that name."""
        ...

    def conversation(self, session: str, run: Callable[..., Any], cwd: Path) -> Path | None:
        """The folder the ended conversation `session` can be reopened in, None when it cannot be; `run` runs a command
        from `cwd` on the session's machine, in its account's environment."""
        ...

    def reopen(self, session: str, line: Path | None, server: str, prompt: str = "") -> list[str] | None:
        """The command that reopens the ended conversation `session` and hands it the text of the file `line` through its
        inbox, removing the file; with no `line` StarPulse writes it there itself. `server` is as `launch` takes it.
        A `prompt` is submitted as its user's own. None where the harness reopens none."""
        ...

    def activity(self, assignee: str, now: float) -> dict[str, Any]:
        """What the session holding a task is doing, `{"state": "unknown"}` when the holder is no running session."""
        ...

    def background_active_at(self, assignee: str) -> float | None:
        """When the background command the session holding a task runs last wrote its output; None when it runs none."""
        ...

    def last_turns(self, asked: Sequence[tuple[str, float | None]], now: float) -> list[str | None]:
        """The `last_turn_at` each asked session's transcript says, whether or not it runs; None when it says none.
        Each is a session and when it last settled or ended, if it has."""
        ...

    def transcript_written(self, session: str) -> float | None:
        """When the session's transcript was last written; None for no session or no transcript."""
        ...

    def user_stopped(self, session: str) -> bool:
        """Whether the user's last action in the session was to stop it; False where the harness records no stop."""
        ...

    def user_wrote_at(self, session: str, since: float) -> float | None:
        """When the user last typed a message in the session, None when not after `since` or the harness does not say."""
        ...

    def entrypoint(self, session: str) -> str:
        """How the session's running process was started, empty when none runs."""
        ...

    def local_id(self, session: str) -> str:
        """The id of the running session `session` names, under any of its ids; empty when none runs."""
        ...

    def consumer_id(self, name: str) -> str:
        """The local id of the running session a consumer named for a holder URL resolves to; empty for any other name."""
        ...

    def consumer_ids(self, names: Collection[str]) -> set[str]:
        """`consumer_id` of each of `names` that names a holder URL, from one read."""
        ...

    def process(self, session: str) -> tuple[str, int] | None:
        """The local id and pid of the session's running process, None when none runs."""
        ...

    def running_session(self, holder: str) -> RunningSession | None:
        """The running process of the session `holder` names, under any of its ids; None when none runs."""
        ...

    def stop(self, running: RunningSession) -> None:
        """End `running`'s process and wait for it to exit; `SessionRefused` when it stays."""
        ...

    def freeze(self, task: str, running: RunningSession) -> None:
        """Halt `running` and the commands it runs in place, held for `task`; `OSError` where it cannot."""
        ...

    def thaw(self, task: str) -> None:
        """Let go of every process `freeze` halted for `task`."""
        ...

    def freeze_through(self, task: str, sessions: Sequence[str], route: Multiplexer) -> None:
        """`freeze` the session whose ids are `sessions` on the machine `route` reaches; `OSError` where it cannot."""
        ...

    def thaw_through(self, task: str, route: Multiplexer) -> None:
        """`thaw` on the machine `route` reaches."""
        ...

    def socket(self, session: str) -> str | None:
        """The inbox socket of the session's running process, None when none runs."""
        ...

    def socket_runs(self, socket: str) -> bool:
        """Whether a running process's record carries the inbox `socket`, under whatever session id it holds now."""
        ...

    def notifier(
        self,
        resume: Sequence[str],
        delivered: Callable[[str, Sequence[Line]], None],
        refresh: Callable[[Registration], bool] | None = None,
        *,
        env_of: Callable[[str], Mapping[str, str]],
        reopen: Callable[[Registration, str], bool] | None = None,
        routes: SessionReach = THIS_MACHINE,
    ) -> Notifier:
        """The notifier that posts to a live session's inbox, else runs `resume` to wake it, in the environment `env_of`
        adds for that session, or `reopen` when `resume` is empty; `delivered` hears each delivery. `refresh` runs before a post to a live session and says
        whether it replaced the session's process. A session `routes` puts on an account's machine is reached there."""
        ...

    def refresh_with(
        self,
        since: Callable[[], float | None],
        task_of: Callable[[str], str | None],
        restart: Callable[[str, str], bool] | None,
        listening: Callable[[str], bool],
    ) -> Callable[[Registration], bool] | None:
        """The `refresh` of a notifier: it calls `restart` (`end_with`'s kind of command) with the session's task to
        restart a live session whose process started before `since()`, the time the MCP tool set last changed, unless
        `listening` says the session was told of the change on its open listen stream; None when the harness cannot tell a
        process's start, or `restart` is None."""
        ...

    def end_with(self, command: Sequence[str]) -> Callable[[str, str], bool] | None:
        """The call that ends a task's sessions by running `command`; None when `command` is empty."""
        ...
