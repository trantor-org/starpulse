"""The built-in session starter: what Sessions starts a task's session with when no `session_start_url` is set.

It opens the configured harness's launch command in the configured terminal (`terminal`, else tmux) as a session named
for the task, in the config's directory, so a fresh `starpulse serve` board needs no start service. A terminal that opens
nothing by itself refuses every such start. A start that names no model uses the harness's default; a deployment that
routes each task to its own model sets `session_start_url` instead.
"""

import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

from starpulse.contracts.adapters import StartFailedError
from starpulse.harness.model.harnesses import Harnesses
from starpulse.sessions.adapters.outbound.session_start import starter
from starpulse.sessions.ports.harness import SessionHarness
from starpulse.sessions.ports.terminal import Terminal

# Names the id the board issued (`$0`) to the launched process and its telemetry, apart from the id its harness uses
_ISSUE_ID = (
    'export STARPULSE_LAUNCH="$0" '
    'OTEL_RESOURCE_ATTRIBUTES="${OTEL_RESOURCE_ATTRIBUTES:+$OTEL_RESOURCE_ATTRIBUTES,}starpulse.session=$0"; '
    'exec "$@"'
)


def scheduler_starter(
    url: str | None, cwd: Path, adapter: SessionHarness, harnesses: Harnesses | None, terminal: Terminal
) -> Callable[..., str]:
    """A start no operator asked for by hand: the service `url` names, else the built-in starter."""
    return starter(url, by="scheduler") or builtin_starter(cwd, adapter, harnesses, terminal=terminal)


def builtin_starter(
    cwd: Path,
    adapter: SessionHarness,
    harnesses: Harnesses | None = None,
    *,
    terminal: Terminal,
    run: Callable[..., Any] = subprocess.run,
    which: Callable[[str], str | None] = shutil.which,
) -> Callable[..., str]:
    """Start a task's session in `terminal`, in `cwd`, and answer the new session's id.

    A terminal that opens nothing by itself, a missing program the terminal or the adapter needs, a session the adapter
    cannot make, or a terminal that cannot start, raises
    `StartFailedError` naming the cause. It starts only the configured harness: another `harness` raises
    `StartFailedError` naming `session_start_url`, the seam that dispatches one.
    `mode` is accepted so the seam matches `session_start_url` and ignored. `verb` is the prompt's verb (`Start`,
    `Resume`, or a policy's). `model` and `effort` pass `--model` and `--effort` as `harnesses` maps them; one it
    does not offer passes neither.
    """

    def start(
        task: str,
        *,
        harness: str | None = None,
        mode: str = "interactive",
        verb: str = "Start",
        model: str | None = None,
        effort: str | None = None,
        text: str | None = None,
        quiet: str | None = None,
    ) -> str:
        _ = mode, text  # `text` is the session-start service's Resume message; the built-in launch takes none
        if quiet:  # every launch here is a new session on a prompt
            raise StartFailedError("the built-in starter cannot reopen a conversation; set session_start_url to do so")
        if harness not in (None, adapter.name):
            raise StartFailedError(
                f"the built-in starter starts only {adapter.name}; set session_start_url to start {harness}"
            )
        if "launch" not in adapter.abilities:
            raise StartFailedError(f"{adapter.name} cannot start a session: it has no launch ability")
        if not terminal.automatic:
            raise StartFailedError(
                'a plain terminal gives no automatic starts; set terminal = "tmux" to start sessions'
            )
        known = harnesses.harnesses.get(adapter.name) if harnesses else None
        for program in terminal.needs:  # before `new_session`, which may create the harness's chat
            if which(program) is None:
                raise StartFailedError(f"the built-in starter needs {program} on PATH")
        session = adapter.new_session(run, cwd)
        launch = adapter.launch(task, verb, known.agents().get((model or "", effort)) if known else None, session)
        if which(launch[0]) is None:
            raise StartFailedError(f"the built-in starter needs {launch[0]} on PATH")
        # A shell in the terminal appends to what it inherits there, which under tmux is the server's environment
        terminal.start(f"starpulse-{task}", ["sh", "-c", _ISSUE_ID, session, *launch], cwd)
        return session

    return start
