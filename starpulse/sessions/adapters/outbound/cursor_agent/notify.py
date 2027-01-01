"""Cursor Agent's notify capability: no inbox socket exists, so an idle session is resumed with its events, on its
account's machine.

Cursor Agent opens no messaging socket a notifier could post to (unlike Claude Code), so this adapter's only path is
the one Claude Code's own notifier falls back to: resume the session with the event text as its next turn. The grace
window keeps a burst of events (several pull-request comments while the session was away) from resuming the same
session more than once.
"""

from collections.abc import Callable, Sequence
from contextlib import nullcontext
from pathlib import PurePosixPath

from starpulse.contracts.tasks.operator_ask import automated
from starpulse.sessions.ports.multiplexer import SessionReach
from starpulse.sessions.ports.notify import Line, Registration

#: Seconds after a resume during which the session counts as starting and is not resumed again.
RESUME_GRACE_S = 120.0


def model_flags(pair: tuple[str, str | None] | None) -> list[str]:
    """The flags that run a `cursor-agent` command on a `(model, effort)`: its model ids carry the effort."""
    return ["--model", pair[0]] if pair else []


#: Names `cursor-agent`'s own worktree, `$0` at a launch that makes it, else the held task's where one exists, as
#: `cursor-agent` places it on the machine this runs on, from the repository this runs in.
_NAME_WORKTREE = """
name="${0:-$STARPULSE_TASK}"
if [ -n "$name" ] && { [ -n "$0" ] || [ -z "$STARPULSE_WORKTREE" ]; } && top=$(git rev-parse --show-toplevel); then
  repo=$(basename "$top" | LC_ALL=C tr '[:upper:]' '[:lower:]' |
    LC_ALL=C sed -E 's/[^a-z0-9._-]+/-/g; s/-+/-/g; s/^-//; s/-$//')
  made="${CURSOR_WORKTREES_ROOT:-$HOME/.cursor/worktrees}/${repo:-worktree}/$name"
  if [ -n "$0" ] || [ -d "$made" ]; then export STARPULSE_WORKTREE="$made"; fi
fi
exec "$@"
"""


def naming_worktree(command: Sequence[str], makes: str = "") -> list[str]:
    """`command`, run so that `STARPULSE_WORKTREE` names `cursor-agent`'s own worktree: the one named `makes`, which
    `command` makes, else the held task's where the variable is empty and that worktree exists."""
    return ["sh", "-c", _NAME_WORKTREE, makes, *command]


def resume_through(
    routes: SessionReach,
    agent: Callable[[str], tuple[str, str | None] | None] = lambda session: None,
    turn_over: Callable[[str], bool] = lambda session: False,
) -> Callable[[Registration, str], bool]:
    """Resume a session on its account's machine, as `routes` starts it, on the model `agent` answers for it. One still up
    is closed first once `turn_over` says its last turn ended, and is otherwise left alone, the resume False.
    `MultiplexerError` when no account's route reaches it or that route is down."""

    def resume(registration: Registration, prompt: str) -> bool:
        session = registration.session
        routes.of(session, registration.config_dir)
        up = routes.running(session)
        if (up and not turn_over(session)) or not routes.usable(session):  # refused before the close
            return False
        command = naming_worktree(
            ["cursor-agent", "--resume", session, *model_flags(agent(session)), "--force", prompt]
        )
        with routes.reopening(session) if up else nullcontext():
            if up:
                routes.close(session)
            return routes.start(session, command, PurePosixPath(registration.cwd))

    return resume


class CursorAgentNotifier:
    def __init__(
        self,
        *,
        resume: Callable[[Registration, str], bool],
        now: Callable[[], float],
        delivered: Callable[[str, Sequence[Line]], None] = lambda session, lines: None,
    ) -> None:
        self._resume, self._now, self._delivered = resume, now, delivered
        self._resumed: dict[str, float] = {}

    def notify(self, registration: Registration, lines: Sequence[Line]) -> bool:
        """Whether the events reached the session via a resume; only the newest event of each subject is sent."""
        lines = list({line.subject: line for line in lines}.values())
        now = self._now()
        last = self._resumed.get(registration.session)
        if last is not None and now - last < RESUME_GRACE_S:
            return False
        if not self._resume(registration, automated("\n".join(line.text for line in lines))):
            return False
        self._resumed[registration.session] = now
        self._delivered(registration.session, lines)
        return True
