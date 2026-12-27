"""A task's workspace: the folder its sessions work in, made before the first and kept when one replaces another.

StarPulse assumes no checkout and no git. The owner chooses the kind in `[workspace]`: `commands` runs the owner's own
two argvs, `harness` leaves the folder to the harness's own feature and records the project it starts in, and `none`
keeps no record at all.
"""

import subprocess
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, NamedTuple

if TYPE_CHECKING:  # a config load reads the settings alone, so it loads no store and no SQLAlchemy
    from starpulse.event_log.store.workspaces import WorkspaceRecords

__all__ = ["NO_WORKSPACE", "REASON_CAP", "Run", "WorkspaceKind", "WorkspaceSettings", "Workspaces", "command_run"]

#: How long a command run for a policy may take.
_COMMAND_S = 60.0
#: How long a `[workspace]` command may take: a new checkout's setup can compile for minutes.
_WORKSPACE_COMMAND_S = 600.0
#: How much of a failed command's output a logged reason keeps.
REASON_CAP = 2000

WorkspaceKind = Literal["harness", "commands", "none"]

#: Runs an argv in the project, and answers why it failed, or None, with what it printed.
Run = Callable[[Sequence[str]], tuple[str | None, str]]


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


def _filled(argv: Sequence[str], **values: str) -> list[str]:
    for name, value in values.items():
        argv = [part.replace("{" + name + "}", value) for part in argv]
    return list(argv)


class Workspaces:
    """Makes and removes the workspaces `records` keeps, as `settings` says, running the owner's commands in
    `project`."""

    def __init__(self, records: WorkspaceRecords, settings: WorkspaceSettings, project: Path) -> None:
        self._records = records
        self._settings = settings
        self._project = project
        self._run = command_run(project, _WORKSPACE_COMMAND_S)

    def read(self, task_id: str) -> dict[str, Any] | None:
        """The record of the task with UUID `task_id`, removed or not."""
        return self._records.read(task_id)

    def make(self, task_id: str, task: str, title: str) -> str | None:
        """Make the workspace of the task with UUID `task_id` and key `task`, unless it has one; why it failed, or
        None. The `make` command's `{id}` is the key and `{title}` the task's title, and the last line it prints is the
        folder it made."""
        held = self._records.read(task_id)
        kind = self._settings.kind
        if kind == "none" or (held is not None and held["removedOn"] is None):
            return None
        folder = str(self._project)
        if kind == "commands":
            failed, printed = self._run(_filled(self._settings.make, id=task, title=title))
            if failed is not None:
                return failed
            folder = next((line.strip() for line in reversed(printed.splitlines()) if line.strip()), "")
            if not (Path(folder).is_absolute() and Path(folder).is_dir()):
                return "the make command printed no folder"
        self._records.keep(task_id, kind, folder)
        return None

    def remove(self, task_id: str, task: str, *, ended: bool) -> str | None:
        """Remove the workspace of a task that has `ended`; why it failed or was kept, or None. A task with none has
        nothing to remove. StarPulse reads no checkout for unsaved work, so it keeps every folder of an open task."""
        held = self._records.read(task_id)
        if held is None or held["removedOn"] is not None:
            return None
        if not ended:
            return f"{task} has not ended, so its workspace is kept"
        if held["kind"] == "commands":
            if not self._settings.remove:
                return "no remove command is configured"
            failed, _ = self._run(_filled(self._settings.remove, id=task, folder=held["folder"]))
            if failed is not None:
                return failed
        self._records.end(task_id)
        return None
