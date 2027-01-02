"""A task's workspace: the folder its sessions work in, made before the first and kept when one replaces another.

StarPulse assumes no checkout and no git. The owner chooses the kind in `[workspace]`: `commands` runs the owner's own
two argvs, `harness` starts each session with the harness's own worktree feature, records the project it starts in and
closes with the harness's own remove, and `none` keeps no record at all. Each runs on the machine of the session's
account, through its adapter, and none on StarPulse's own.
"""

import secrets
import subprocess
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, Literal, NamedTuple

from starpulse.contracts.values.record import REASON_CAP
from starpulse.sessions.ports.multiplexer import Multiplexer, MultiplexerError, project_on

if TYPE_CHECKING:  # a config load reads the settings alone, so it loads no store and no SQLAlchemy
    from starpulse.event_log.store.workspaces import WorkspaceRecords

__all__ = [
    "NO_WORKSPACE",
    "HeldSession",
    "Run",
    "WorkspaceKind",
    "WorkspaceSettings",
    "Workspaces",
    "command_run",
    "route_run",
]

#: How long a command run for a policy may take.
_COMMAND_S = 60.0
#: How long a `[workspace]` command may take: a new checkout's setup can compile for minutes.
_WORKSPACE_COMMAND_S = 600.0
# A route merges the two outputs, so what the command printed is held back until its errors are out, after a line `$1`
# names
_PRINTED_LAST = """mark=$1; shift; out=$("$@"); code=$?; printf '\\n%s\\n%s\\n' "$mark" "$out"; exit "$code" """
# Runs the argv where the folder `$0` names is, so a retry, or a machine that never held it, is no failure
_WHERE_HELD = """[ ! -d "$0" ] || exec "$@" """

WorkspaceKind = Literal["harness", "commands", "none"]

#: Runs an argv in the project, and answers why it failed, or None, with what it printed.
Run = Callable[[Sequence[str]], tuple[str | None, str]]


class HeldSession(NamedTuple):
    """A session that used a task's workspace: the route to its machine, None where no adapter reaches it, and the argv its harness
    removes its worktree with there, empty where the harness has none. `account` is the `(harness, name)` of the account
    `route` reaches."""

    route: Multiplexer | None
    remove: tuple[str, ...]
    account: tuple[str, str] | None = None


class WorkspaceSettings(NamedTuple):
    """The `[workspace]` table: the kind of workspace a task gets and, for `commands`, the owner's two argvs."""

    kind: WorkspaceKind = "none"
    make: tuple[str, ...] = ()
    remove: tuple[str, ...] = ()


#: What a config without a `[workspace]` table holds.
NO_WORKSPACE = WorkspaceSettings()


def command_run(cwd: Path | None) -> Run:
    """A `Run` in `cwd` with no shell, which gives a command `_COMMAND_S`."""

    def ran(argv: Sequence[str]) -> tuple[str | None, str]:
        try:
            done = subprocess.run(
                argv, cwd=cwd, capture_output=True, text=True, errors="replace", timeout=_COMMAND_S, check=False
            )
        except (OSError, ValueError, subprocess.TimeoutExpired) as exc:  # ValueError: a NUL in an argument
            return str(exc)[:REASON_CAP], ""
        if done.returncode == 0:
            return None, done.stdout
        return f"exit {done.returncode}: {(done.stderr.strip() or done.stdout.strip())[-REASON_CAP:]}", done.stdout

    return ran


def route_run(route: Multiplexer, cwd: Path, limit: float = _COMMAND_S) -> Run:
    """A `Run` in `cwd` on the machine `route` reaches, which answers the command's own output apart from its errors and
    gives a command `limit` seconds."""

    def ran(argv: Sequence[str]) -> tuple[str | None, str]:
        try:
            mark = secrets.token_hex(16)  # no error the command writes can name it
            wrapped = ["sh", "-c", _PRINTED_LAST, "sh", mark, *argv]
            done = route.run(wrapped, PurePosixPath(cwd), timeout=limit)
        except MultiplexerError as exc:
            return str(exc)[:REASON_CAP], ""
        errors, marked, printed = done.output.partition(f"\n{mark}\n")
        said = errors + printed  # with no line named, all of it is errors
        if done.exit_code == 0:
            return None, printed if marked else said
        return f"exit {done.exit_code}: {said.strip()[-REASON_CAP:]}", printed

    return ran


def folder_answer(folder: str, route: Multiplexer, cwd: Path, limit: float = _COMMAND_S) -> tuple[str, str | None]:
    """`there` or `absent`, as the machine of `route` says of the directory `folder`, and why it could not say."""
    # the answer is printed, so an exit that is not the folder's absence stays a failure
    check = ["sh", "-c", 'test -d "$0" && echo there || echo absent', folder]
    failed, printed = route_run(route, cwd, limit)(check)
    return "".join(printed.splitlines()[-1:]), failed


def _filled(argv: Sequence[str], **values: str) -> list[str]:
    for name, value in values.items():
        argv = [part.replace("{" + name + "}", value) for part in argv]
    return list(argv)


class Workspaces:
    """Makes and removes the workspaces `records` keeps, as `settings` says, running the owner's commands on the
    machine of the `route` a call names, in the project folder its account names, else `project`; a call that names none makes or removes nothing. `adapters`
    reaches the machine of an account a record says a folder was made on."""

    def __init__(
        self,
        records: WorkspaceRecords,
        settings: WorkspaceSettings,
        project: Path,
        adapters: Mapping[tuple[str, str], Multiplexer] | None = None,
    ) -> None:
        self._records = records
        self._settings = settings
        self._project = project
        self._adapters = adapters or {}

    def read(self, task_id: str) -> dict[str, Any] | None:
        """The record of the task with UUID `task_id`, removed or not."""
        return self._records.read(task_id)

    def _there(self, folder: str, route: Multiplexer) -> tuple[bool, str | None]:
        """Whether `folder` is a directory on the machine of `route`, and why that machine could not say."""
        said, failed = folder_answer(folder, route, project_on(route, self._project), _WORKSPACE_COMMAND_S)
        return said == "there", failed

    def make(
        self,
        task_id: str,
        task: str,
        title: str,
        route: Multiplexer | None = None,
        account: tuple[str, str] | None = None,
    ) -> str | None:
        """Make the workspace of the task with UUID `task_id` and key `task`, unless it has one; why it failed, or
        None. The `make` command's `{id}` is the key and `{title}` the task's title, and the last line it prints is the
        folder it made. A `commands` workspace whose folder the machine lacks is made again there, and one is made only
        where a `route` reaches. `account` is the one `route` reaches, which the record keeps."""
        held = self._records.read(task_id)
        kind = self._settings.kind
        if kind == "none":
            return None
        live = held if held is not None and held["removedOn"] is None else None
        if live and not (kind == live["kind"] == "commands"):
            return None
        folder = str(self._project)  # a harness's record names this one, whatever each account's machine calls it
        if kind == "commands":
            if route is None:
                return f"no adapter reaches a machine to make {task}'s workspace on"
            if live:
                there, failed = self._there(live["folder"], route)
                if there or failed:
                    return failed
            failed, printed = route_run(route, project_on(route, self._project), _WORKSPACE_COMMAND_S)(
                _filled(self._settings.make, id=task, title=title)
            )
            if failed is not None:
                return failed
            folder = next((line.strip() for line in reversed(printed.splitlines()) if line.strip()), "")
            there, failed = self._there(folder, route) if Path(folder).is_absolute() else (False, None)
            if not there:
                return failed or "the make command printed no folder"
        self._records.keep(task_id, kind, folder, replaces=live["folder"] if live else None, made_by=account)
        return None

    def remove(self, task_id: str, task: str, *, ended: bool, sessions: Sequence[HeldSession] = ()) -> str | None:
        """Remove the workspace of a task that has `ended`; why it failed or was kept, or None. A task with none has
        nothing to remove. StarPulse reads no checkout for unsaved work, so it keeps every folder of an open task.

        The `remove` command runs for each folder made for the task, on each machine of `sessions`, and each it was made
        on, that holds it; any failure keeps the record. A harness's workspace is removed by the harness, oldest session
        first, as only the session that made a worktree removes it. Every session is asked, and any refusal keeps the
        record, for the first one's reason."""
        held = self._records.read(task_id)
        if held is None or held["removedOn"] is not None:
            return None
        if not ended:
            return f"{task} has not ended, so its workspace is kept"
        if held["kind"] == "commands":
            if not self._settings.remove:
                return "no remove command is configured"
            if failed := self._remove_folders(task_id, task, [each.route for each in sessions if each.route]):
                return failed
        else:
            refused: list[str] = []
            for session in sessions:
                failed = "its harness removes no worktree"
                if not session.route:
                    failed = "no adapter reaches the account of a session that used it"
                elif session.remove:
                    there = project_on(session.route, self._project)
                    failed, _ = route_run(session.route, there, _WORKSPACE_COMMAND_S)(session.remove)
                if failed is not None:
                    refused.append(failed)
            if refused:
                return f"{task}'s worktree is kept: {refused[0]}"
        self._records.end(task_id)
        return None

    def _remove_folders(self, task_id: str, task: str, routes: Sequence[Multiplexer]) -> str | None:
        # every pair is tried, so a machine that cannot be reached leaves no other machine's folder behind
        failures = []
        folders, made_by = self._records.made(task_id)
        reached = list(routes)
        # a folder's machine has no session where the start that made it there failed
        for account in filter(None, made_by):
            if route := self._adapters.get(account):
                reached.append(route)
            else:
                gone = f"no adapter reaches the {account[0]} account {account[1]}"
                failures.append(f"{gone}, so the folder made on its machine is kept")
        if not (reached or failures):
            return "its record names no account and no adapter reaches a session of its, so its folder is kept"
        for route in dict.fromkeys(reached):
            for folder in folders:
                command = _filled(self._settings.remove, id=task, folder=folder)
                failed, _ = route_run(route, project_on(route, self._project), _WORKSPACE_COMMAND_S)(
                    ["sh", "-c", _WHERE_HELD, folder, *command]
                )
                if failed is not None:
                    failures.append(failed)
        return "; ".join(failures)[:REASON_CAP] or None
