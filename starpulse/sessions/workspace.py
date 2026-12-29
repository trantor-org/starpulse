"""A task's workspace: the folder its sessions work in, made before the first and kept when one replaces another.

StarPulse assumes no checkout and no git. The owner chooses the kind in `[workspace]`: `commands` runs the owner's own
two argvs, `harness` starts each session with the harness's own worktree feature, records the project it starts in and
closes with the harness's own remove, and `none` keeps no record at all. Each runs on the machine of the session's
account, through its route, else on this one.
"""

import subprocess
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, Literal, NamedTuple

from starpulse.sessions.ports.multiplexer import Multiplexer, MultiplexerError

if TYPE_CHECKING:  # a config load reads the settings alone, so it loads no store and no SQLAlchemy
    from starpulse.event_log.store.workspaces import WorkspaceRecords

__all__ = [
    "NO_WORKSPACE",
    "REASON_CAP",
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
#: How much of a failed command's output a logged reason keeps.
REASON_CAP = 2000
# A route merges the two outputs, so what the command printed is held back until its errors are out
_PRINTED_LAST = """out=$("$@"); code=$?; printf '%s\\n' "$out"; exit "$code" """
# Runs the argv where the folder `$0` names is, so a retry, or a machine that never held it, is no failure
_WHERE_HELD = """[ ! -d "$0" ] || exec "$@" """

WorkspaceKind = Literal["harness", "commands", "none"]

#: Runs an argv in the project, and answers why it failed, or None, with what it printed.
Run = Callable[[Sequence[str]], tuple[str | None, str]]


class HeldSession(NamedTuple):
    """A session that used a task's workspace: the route to its machine, None for this one, and the argv its harness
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


def command_run(cwd: Path | None, limit: float = _COMMAND_S) -> Run:
    """A `Run` in `cwd` with no shell, which gives a command `limit` seconds."""

    def ran(argv: Sequence[str]) -> tuple[str | None, str]:
        try:
            done = subprocess.run(
                argv, cwd=cwd, capture_output=True, text=True, errors="replace", timeout=limit, check=False
            )
        except (OSError, ValueError, subprocess.TimeoutExpired) as exc:  # ValueError: a NUL in an argument
            return str(exc)[:REASON_CAP], ""
        if done.returncode == 0:
            return None, done.stdout
        return f"exit {done.returncode}: {(done.stderr.strip() or done.stdout.strip())[-REASON_CAP:]}", done.stdout

    return ran


def route_run(route: Multiplexer, cwd: Path, limit: float = _COMMAND_S) -> Run:
    """A `Run` in `cwd` on the machine `route` reaches, printing errors first and the command's own output last, which
    gives a command `limit` seconds."""

    def ran(argv: Sequence[str]) -> tuple[str | None, str]:
        try:
            wrapped = ["sh", "-c", _PRINTED_LAST, "sh", *argv]
            done = route.run(wrapped, PurePosixPath(cwd), timeout=limit)
        except MultiplexerError as exc:
            return str(exc)[:REASON_CAP], ""
        if done.exit_code == 0:
            return None, done.output
        return f"exit {done.exit_code}: {done.output.strip()[-REASON_CAP:]}", done.output

    return ran


def _filled(argv: Sequence[str], **values: str) -> list[str]:
    for name, value in values.items():
        argv = [part.replace("{" + name + "}", value) for part in argv]
    return list(argv)


class Workspaces:
    """Makes and removes the workspaces `records` keeps, as `settings` says, running the owner's commands in
    `project`, on the machine of the `route` a call names, else on this one. `adapters` reaches the machine of an
    account a record says a folder was made on."""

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
        self._run = command_run(project, _WORKSPACE_COMMAND_S)

    def read(self, task_id: str) -> dict[str, Any] | None:
        """The record of the task with UUID `task_id`, removed or not."""
        return self._records.read(task_id)

    def _runner(self, route: Multiplexer | None) -> Run:
        return route_run(route, self._project, _WORKSPACE_COMMAND_S) if route else self._run

    def _there(self, folder: str, route: Multiplexer | None) -> tuple[bool, str | None]:
        """Whether `folder` is a directory on the machine of `route`, and why that machine could not say."""
        if not route:
            return Path(folder).is_dir(), None
        # the answer is printed, so an exit that is not the folder's absence stays a failure
        check = ["sh", "-c", 'test -d "$0" && echo there || echo absent', folder]
        failed, printed = self._runner(route)(check)
        return printed.splitlines()[-1:] == ["there"], failed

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
        folder it made. A `commands` workspace whose folder the machine lacks is made again there. `account` is the one
        `route` reaches, which the record keeps."""
        held = self._records.read(task_id)
        kind = self._settings.kind
        if kind == "none":
            return None
        live = held if held is not None and held["removedOn"] is None else None
        if live:
            if not (kind == live["kind"] == "commands"):
                return None
            there, failed = self._there(live["folder"], route)
            if there or failed:
                return failed
        folder = str(self._project)
        if kind == "commands":
            failed, printed = self._runner(route)(_filled(self._settings.make, id=task, title=title))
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
            if failed := self._remove_folders(task_id, task, [session.route for session in sessions]):
                return failed
        else:
            refused: list[str] = []
            for session in sessions:
                failed = "its harness removes no worktree"
                if session.remove:
                    failed, _ = self._runner(session.route)(session.remove)
                if failed is not None:
                    refused.append(failed)
            if refused:
                return f"{task}'s worktree is kept: {refused[0]}"
        self._records.end(task_id)
        return None

    def _remove_folders(self, task_id: str, task: str, routes: Sequence[Multiplexer | None]) -> str | None:
        # every pair is tried, so a machine that cannot be reached leaves no other machine's folder behind
        failures = []
        folders, made_by = self._records.made(task_id)
        reached = list(routes)
        # a folder's machine has no session where the start that made it there failed; a record older than `made_by` names
        # none, so this one is asked
        for account in made_by or [None]:
            route = self._adapters.get(account) if account else None
            if account and not route:
                gone = f"no adapter reaches the {account[0]} account {account[1]}"
                failures.append(f"{gone}, so the folder made on its machine is kept")
            else:
                reached.append(route)
        for route in dict.fromkeys(reached):
            for folder in folders:
                command = _filled(self._settings.remove, id=task, folder=folder)
                failed, _ = self._runner(route)(["sh", "-c", _WHERE_HELD, folder, *command])
                if failed is not None:
                    failures.append(failed)
        return "; ".join(failures)[:REASON_CAP] or None
