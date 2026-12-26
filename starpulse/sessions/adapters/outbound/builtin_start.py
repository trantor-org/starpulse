"""The built-in session starter: what Sessions starts a task's session with when no `session_start_url` is set.

It opens the configured harness's launch command in the configured terminal (`terminal`, else tmux) as a session named
for the task, in the config's directory, so a fresh `starpulse serve` board needs no start service. A terminal that opens
nothing by itself refuses every such start. A start that names no model uses the harness's default; a deployment that
routes each task to its own model sets `session_start_url` instead.
"""

import logging
import os
import shutil
import subprocess
from collections.abc import Callable, Collection, Sequence
from functools import partial
from pathlib import Path
from typing import Any

from sqlalchemy import Engine

from starpulse.contracts.adapters import StartFailedError
from starpulse.event_log import session_tasks
from starpulse.harness.model.harnesses import Harnesses
from starpulse.sessions.adapters.outbound.session_start import starter
from starpulse.sessions.ports.harness import Account, SessionHarness
from starpulse.sessions.ports.terminal import Terminal

logger = logging.getLogger(__name__)

# Names the id the board issued (`$0`) to the launched process and its telemetry, apart from the id its harness uses
_ISSUE_ID = (
    'export STARPULSE_LAUNCH="$0" '
    'OTEL_RESOURCE_ATTRIBUTES="${OTEL_RESOURCE_ATTRIBUTES:+$OTEL_RESOURCE_ATTRIBUTES,}starpulse.session=$0"; '
    'exec "$@"'
)


def scheduler_starter(
    url: str | None,
    cwd: Path,
    adapter: SessionHarness,
    harnesses: Harnesses | None,
    terminal: Terminal,
    accounts: Sequence[Account] = (),
    engine: Engine | None = None,
    woken: Callable[[str], str | None] | None = None,
    held: Callable[[str], Collection[str]] = lambda harness: (),
    allow_full: Callable[[], bool] = lambda: False,
) -> Callable[..., str]:
    """A start no operator asked for by hand: the service `url` names, else the built-in starter."""
    return starter(url, by="scheduler") or builtin_starter(
        cwd,
        adapter,
        harnesses,
        terminal=terminal,
        accounts=accounts,
        engine=engine,
        woken=woken,
        held=held,
        allow_full=allow_full,
    )


def _next_account(
    adapter: SessionHarness,
    accounts: Sequence[Account],
    held: Callable[[str], Collection[str]],
    allow_full: Callable[[], bool],
) -> Account | None:
    mine = [account for account in accounts if account.harness == adapter.name]
    if not mine:
        return None
    stopped = held(adapter.name)
    usable = [account for account in mine if account.name not in stopped]
    free = next(iter(adapter.accounts_with_room(usable)), None)
    if free is None and usable and allow_full():
        free = usable[0]  # full by its usage, not refusing: a stopped one stays refused
    if free is None:
        raise StartFailedError(f"no {adapter.name} account has room: each is full")
    return free


def builtin_starter(
    cwd: Path,
    adapter: SessionHarness,
    harnesses: Harnesses | None = None,
    *,
    terminal: Terminal,
    accounts: Sequence[Account] = (),
    engine: Engine | None = None,
    woken: Callable[[str], str | None] | None = None,
    held: Callable[[str], Collection[str]] = lambda harness: (),
    allow_full: Callable[[], bool] = lambda: False,
    run: Callable[..., Any] = subprocess.run,
    which: Callable[[str], str | None] = shutil.which,
) -> Callable[..., str]:
    """Start a task's session in `terminal`, in `cwd`, and answer the new session's id.

    With `accounts` of the adapter's harness, the session runs on the best one the adapter reports room on that `held`
    does not name, and its row in `engine` names it. With none, `allow_full` takes a full one `held` does not name,
    else `StartFailedError`.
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
        account = _next_account(adapter, accounts, held, allow_full)
        env = account.env if account else {}
        session = adapter.new_session(partial(run, env={**os.environ, **env}) if env else run, cwd)
        launch = adapter.launch(task, verb, known.agents().get((model or "", effort)) if known else None, session)
        if which(launch[0]) is None:
            raise StartFailedError(f"the built-in starter needs {launch[0]} on PATH")
        if env:
            launch = ["env", *(f"{name}={value}" for name, value in env.items()), *launch]
        # A shell in the terminal appends to what it inherits there, which under tmux is the server's environment
        terminal.start(f"starpulse-{task}", ["sh", "-c", _ISSUE_ID, session, *launch], cwd)
        if account and engine is not None:
            # the row is made here, so the session's own report adds nothing: it takes the start's reason now
            try:
                reason = (woken(task) if woken else None) or "claim"
                session_tasks.bind(engine, adapter.name, session, task, reason=reason, account=account.name)
            except Exception:
                # the session runs: a raise would report it unstarted and start another
                logger.warning("cannot record that %s runs on account %s", session, account.name, exc_info=True)
        return session

    return start
