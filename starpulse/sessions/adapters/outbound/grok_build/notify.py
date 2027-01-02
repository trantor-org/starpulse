"""Grok Build's notify capability: it opens no messaging socket, so an idle session is resumed with its events
(`resumed_sessions.ResumedNotifier`), on its account's machine.
"""

from collections.abc import Callable, Sequence

from starpulse.sessions.adapters.outbound import resumed_sessions
from starpulse.sessions.adapters.outbound.grok_build.models import model_flags
from starpulse.sessions.ports.harness import Reach
from starpulse.sessions.ports.multiplexer import SessionReach
from starpulse.sessions.ports.notify import Registration

#: What every `grok` command a session runs on ends its flags with: the folder's hooks and rules trusted, and no tool
#: call stopping to be approved in a terminal nobody watches. Deny rules still hold.
UNATTENDED = ("--trust", "--always-approve")


#: Runs a command in Grok's own worktree of this repository, named in `STARPULSE_WORKTREE`: the one named `$0` at a
#: launch, made where there is none, else the held task's where one exists. Grok is asked to make it, and it is found by
#: the repository it belongs to, since how Grok names a repository's folder of worktrees is its own.
_IN_WORKTREE = """
name="${0:-$STARPULSE_TASK}" made=
if [ -n "$name" ] && top=$(git rev-parse --show-toplevel); then
  below=$(git rev-parse --show-prefix)
  ours=$(git rev-parse --path-format=absolute --git-common-dir)
  for at in "${GROK_HOME:-$HOME/.grok}"/worktrees/*/"$name"; do
    theirs=$(git -C "$at" rev-parse --path-format=absolute --git-common-dir 2>/dev/null)
    if [ "$theirs" = "$ours" ]; then made=$at; break; fi
  done
  if [ -z "$made" ] && [ -n "$0" ]; then made=$(cd "$top" && grok worktree create "$0") || exit; fi
  if [ -n "$made" ]; then
    export STARPULSE_WORKTREE="$made"
    cd "$made/$below" 2>/dev/null || cd "$made" || exit
  fi
fi
[ -z "$0" ] || [ -n "$made" ] || exit 1
exec "$@"
"""


def naming_worktree(command: Sequence[str], makes: str = "") -> list[str]:
    """`command`, run in Grok's own worktree and told its folder: the one named `makes`, else the held task's."""
    return ["sh", "-c", _IN_WORKTREE, makes, *command]


def reopening(session: str, agent: tuple[str, str | None] | None, prompt: str = "") -> list[str]:
    """The command that reopens `session` on `agent`'s model, with `prompt` as its next turn."""
    return naming_worktree(["grok", "-r", session, *model_flags(agent), *UNATTENDED, *([prompt] if prompt else [])])


def resume_through(
    routes: SessionReach,
    agent: Callable[[str], tuple[str, str | None] | None] = lambda session: None,
    turn_over: Callable[[str, Reach], bool] = lambda session, reach: False,
) -> Callable[[Registration, str], bool]:
    """`resumed_sessions.resume_through` of a Grok session, on the model `agent` answers for it."""
    return resumed_sessions.resume_through(
        routes, lambda session, prompt: reopening(session, agent(session), prompt), turn_over
    )
