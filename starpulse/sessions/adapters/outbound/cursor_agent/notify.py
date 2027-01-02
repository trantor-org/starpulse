"""Cursor Agent's notify capability: no inbox socket exists, so an idle session is resumed with its events, on its
account's machine.

Cursor Agent opens no messaging socket a notifier could post to (unlike Claude Code), so this adapter's only path is
the one Claude Code's own notifier falls back to: resume the session with the event text as its next turn
(`resumed_sessions.ResumedNotifier`).
"""

from collections.abc import Callable, Sequence

from starpulse.sessions.adapters.outbound import resumed_sessions
from starpulse.sessions.adapters.outbound.resumed_sessions import RESUME_GRACE_S, ResumedNotifier
from starpulse.sessions.ports.harness import Reach
from starpulse.sessions.ports.multiplexer import SessionReach
from starpulse.sessions.ports.notify import Registration

__all__ = ["RESUME_GRACE_S", "CursorAgentNotifier", "model_flags", "naming_worktree", "resume_through"]

CursorAgentNotifier = ResumedNotifier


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
    turn_over: Callable[[str, Reach], bool] = lambda session, reach: False,
) -> Callable[[Registration, str], bool]:
    """`resumed_sessions.resume_through` of a Cursor chat, on the model `agent` answers for it."""

    def command(session: str, prompt: str) -> list[str]:
        return naming_worktree(["cursor-agent", "--resume", session, *model_flags(agent(session)), "--force", prompt])

    return resumed_sessions.resume_through(routes, command, turn_over)
