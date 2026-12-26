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

from sqlalchemy import select

from starpulse.contracts.adapters import StartFailedError
from starpulse.event_log import events, session_tasks
from starpulse.event_log.event_log import EventLog
from starpulse.event_log.readmodel import task_uuid
from starpulse.event_log.readmodel.read_model import ReadModel
from starpulse.event_log.store.workspaces import WorkspaceRecords
from starpulse.harness.model.harness import HARNESS, LAUNCH
from starpulse.harness.model.harnesses import Harnesses
from starpulse.sessions.adapters.outbound.session_start import starter
from starpulse.sessions.ports.harness import Account, SessionHarness
from starpulse.sessions.ports.terminal import Terminal
from starpulse.sessions.workspace import NO_WORKSPACE, Workspaces, WorkspaceSettings, command_run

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
    woken: Callable[[str], str | None] | None = None,
    held: Callable[[str], Collection[str]] = lambda harness: (),
    allow_full: Callable[[], bool] = lambda: False,
    log: EventLog | None = None,
    workspace: WorkspaceSettings = NO_WORKSPACE,
) -> Callable[..., str]:
    """A start no operator asked for by hand: the service `url` names, else the built-in starter."""
    return starter(url, by="scheduler") or builtin_starter(
        cwd,
        adapter,
        harnesses,
        terminal=terminal,
        accounts=accounts,
        woken=woken,
        held=held,
        allow_full=allow_full,
        log=log,
        workspace=workspace,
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
    woken: Callable[[str], str | None] | None = None,
    held: Callable[[str], Collection[str]] = lambda harness: (),
    allow_full: Callable[[], bool] = lambda: False,
    log: EventLog | None = None,
    workspace: WorkspaceSettings = NO_WORKSPACE,
    run: Callable[..., Any] = subprocess.run,
    which: Callable[[str], str | None] = shutil.which,
) -> Callable[..., str]:
    """Start a task's session in `terminal`, in its `workspace` else `cwd`, and answer the new session's id.

    Into `log` go the launch's facts, each one a rule triggers on: `START_ASKED`, `ROOM_FOUND`, then, where a workspace
    is configured, `WORKSPACE_READY`, or `WORKSPACE_FAILED`, which launches nothing. A start this config cannot make
    records none. The session's row in `log`'s store names its task from the start.

    With `accounts` of the adapter's harness, the session runs on the best one the adapter reports room on that `held`
    does not name, and its row names it. With none, `allow_full` takes a full one `held` does not name,
    else `StartFailedError`.
    A terminal that opens nothing by itself, a missing program the terminal or the adapter needs, a session the adapter
    cannot make, or a terminal that cannot start, raises
    `StartFailedError` naming the cause. It starts only the configured harness: another `harness` raises
    `StartFailedError` naming `session_start_url`, the seam that dispatches one.
    `mode` is accepted so the seam matches `session_start_url` and ignored. `verb` is the prompt's verb (`Start`,
    `Resume`, or a policy's). `model` and `effort` pass `--model` and `--effort` as `harnesses` maps them; one it
    does not offer passes neither.
    """

    project = cwd.resolve()
    workspaces = (
        None
        if log is None or workspace.kind == "none"
        else Workspaces(WorkspaceRecords(log.engine), workspace, project, command_run(project))
    )

    def fact(machine: str, event: str, task: str, **data: str) -> None:
        if log is not None:
            events.publish(machine, event, actor=adapter.name, task=task, data=data or None, log=log)

    def folder(task: str) -> Path:
        """The folder `task`'s session opens in: its workspace, made now unless it has one, else `cwd`."""
        if log is None or workspaces is None:
            return cwd
        with log.engine.connect() as db:
            uuid = db.execute(select(task_uuid.of(task))).scalar_one()
        title = ReadModel(log.engine).titled([task]).get(task, {}).get("title") or ""
        if (failed := workspaces.make(uuid, task, title)) is not None:
            fact(LAUNCH.name, "WORKSPACE_FAILED", task, reason=failed)
            raise StartFailedError(f"the workspace of {task} was not made: {failed}")
        fact(LAUNCH.name, "WORKSPACE_READY", task)
        made = workspaces.read(uuid)
        return Path(made["folder"]) if made else cwd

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
        fact(LAUNCH.name, "START_ASKED", task)
        account = _next_account(adapter, accounts, held, allow_full)
        env = account.env if account else {}
        fact(LAUNCH.name, "ROOM_FOUND", task)
        opens_in = folder(task)
        session = adapter.new_session(partial(run, env={**os.environ, **env}) if env else run, opens_in)
        launch = adapter.launch(task, verb, known.agents().get((model or "", effort)) if known else None, session)
        if which(launch[0]) is None:
            raise StartFailedError(f"the built-in starter needs {launch[0]} on PATH")
        if env:
            launch = ["env", *(f"{name}={value}" for name, value in env.items()), *launch]
        # A shell in the terminal appends to what it inherits there, which under tmux is the server's environment
        terminal.start(f"starpulse-{task}", ["sh", "-c", _ISSUE_ID, session, *launch], opens_in)
        if log is not None:
            # the session holds its task from here: the row is made now, so its own report adds nothing to it and it
            # takes the start's reason and account
            try:
                reason = (woken(task) if woken else None) or "claim"
                named = account.name if account else None
                session_tasks.bind(log.engine, adapter.name, session, task, reason=reason, account=named)
            except Exception:
                # the session runs: a raise would report it unstarted and start another
                logger.warning("cannot record that %s runs %s", session, task, exc_info=True)
        if not adapter.reports_open:
            fact(HARNESS.name, "SESSION_STARTED", task, session=session)
        return session

    return start
