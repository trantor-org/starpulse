"""Halt a session in place through Linux's cgroup freezer.

A freeze writes `cgroup.freeze` on the session's control group, then on each other group a process of it has started,
so a running command halts too. A group stays frozen while any holder holds it: a task's freeze marks it
`agent-scope-holds/<group name>/task-N` under the user's runtime directory, and a halt of the host's own marks it
`overload-holds/<group name>` beside that. A thaw removes the task's marks and thaws only a group with none left. A
group this user cannot write is a unit of the system manager, so systemd is asked to freeze or thaw it.
"""

import os
import re
import select
import subprocess
import time
from collections.abc import Collection, Generator
from contextlib import contextmanager, suppress
from pathlib import Path
lazy import fcntl

_SYSTEMD_TIMEOUT_S = 30
_SYSTEMD_MANAGER = ("org.freedesktop.systemd1", "/org/freedesktop/systemd1", "org.freedesktop.systemd1.Manager")
_FROZEN_WITHIN_S = 2.0
_FREEZE = "cgroup.freeze"


def write_flag(path: Path, value: str) -> None:
    """Write a control group's `cgroup.freeze`, through systemd where this user cannot; `OSError` when neither takes.
    systemd is asked over D-Bus, not by `systemctl freeze`, which also takes a unit reference: a wider polkit grant."""
    try:
        path.write_text(value)
        return
    except PermissionError:
        method = "FreezeUnit" if value == "1" else "ThawUnit"
    argv = ["busctl", "--system", "call", *_SYSTEMD_MANAGER, method, "s", path.parent.name]
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=_SYSTEMD_TIMEOUT_S, check=False)
    except subprocess.TimeoutExpired as slow:
        raise OSError(f"{' '.join(argv)}: {slow}") from slow
    if done.returncode:
        raise OSError(f"{' '.join(argv)}: {done.stderr.strip() or f'exit {done.returncode}'}")


@contextmanager
def _locked(folder: Path, name: str) -> Generator[None]:
    """The lock every holder takes on a group's name before it changes the group's marks or flag."""
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / f"{name}.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def _holder(task: str) -> str:
    return "task-" + re.sub(r"\D", "", task)


def _members(group: Path) -> set[int]:
    return {int(pid) for pid in (group / "cgroup.procs").read_text().split()}


def _settled(group: Path) -> None:
    """Wait, briefly, for the kernel to report `group` frozen: it freezes asynchronously, and a process still running in
    it can start a group the scan for its commands would miss."""
    deadline = time.monotonic() + _FROZEN_WITHIN_S
    with suppress(FileNotFoundError), (group / "cgroup.events").open() as events:
        poller = select.poll()
        poller.register(events, select.POLLPRI | select.POLLERR)
        while "frozen 1" not in events.read().splitlines():
            if (left := deadline - time.monotonic()) <= 0:
                return
            poller.poll(left * 1000)
            events.seek(0)


def _descendants(parents: dict[int, int], pids: set[int]) -> set[int]:
    found: set[int] = set()
    reached = pids
    while reached := {child for child, parent in parents.items() if parent in reached} - found:
        found |= reached
    return found


def _ancestors(parents: dict[int, int], pid: int) -> set[int]:
    found: set[int] = set()
    while (pid := parents.get(pid, 0)) and pid not in found:
        found.add(pid)
    return found


class CgroupFreezer:
    def __init__(
        self, cgroup_root: Path = Path("/sys/fs/cgroup"), proc: Path = Path("/proc"), holds: Path | None = None
    ) -> None:
        self._root, self._proc, self._given_holds = cgroup_root, proc, holds

    @property
    def _holds(self) -> Path:  # read on use: only a POSIX host has a uid
        return self._given_holds or Path(f"/run/user/{os.getuid()}/agent-scope-holds")

    def supported(self) -> bool:
        return (self._root / "cgroup.controllers").is_file()

    def freeze(self, task: str, pid: int, sessions: Collection[int]) -> None:
        """Halt the group of `pid`, then of every command it runs, held for `task`. A group that also holds this server,
        one of the other `sessions` or a process that started `pid` is not the session's own, so it is left running and
        `OSError` says so."""
        who = _holder(task)
        with _locked(self._holds, who):
            if (own := self._group(pid)) is None:
                raise OSError(f"pid {pid} has no control group of its own")
            parents = self._parents()
            others = set(sessions) | _ancestors(parents, pid)
            strangers = {os.getpid()} | (others - {pid} - _descendants(parents, {pid}))
            self._hold(own, who, strangers)
            _settled(own)
            commands = {self._group(child) for child in _descendants(self._parents(), _members(own))} - {own, None}
            for group in sorted(filter(None, commands)):
                with suppress(FileNotFoundError):  # a command that ended needs no halt
                    self._hold(group, who, strangers)

    def thaw(self, task: str) -> None:
        """Let go of what `freeze` halted for `task`."""
        who = _holder(task)
        with _locked(self._holds, who):
            for marker in sorted(self._holds.glob(f"*/{who}")):
                self._release(Path(marker.read_text()), who)

    def _group(self, pid: int) -> Path | None:
        """The folder of `pid`'s control group; None for a process that ended or sits in the root group."""
        with suppress(FileNotFoundError, ProcessLookupError):
            for line in (self._proc / str(pid) / "cgroup").read_text().splitlines():
                if line.startswith("0::/") and line != "0::/":
                    return self._root / line.removeprefix("0::/")
        return None

    def _parents(self) -> dict[int, int]:
        parents: dict[int, int] = {}
        for stat in self._proc.glob("[0-9]*/stat"):
            with suppress(FileNotFoundError, ProcessLookupError):  # it ended during the scan
                parents[int(stat.parent.name)] = int(stat.read_bytes().rpartition(b")")[2].split()[1])
        return parents

    def _hold(self, group: Path, who: str, strangers: set[int]) -> None:
        if shared := _members(group) & strangers:
            raise OSError(f"{group.name} also holds pid {min(shared)}, so it is not this session's own group")
        with _locked(self._holds, group.name):
            marker = self._holds / group.name / who
            marker.parent.mkdir(exist_ok=True)
            marker.write_text(str(group))
            write_flag(group / _FREEZE, "1")

    def _release(self, group: Path, who: str) -> None:
        """The mark stays until the thaw is written, so a refused thaw is retried by the next one."""
        marker = self._holds / group.name / who
        with _locked(self._holds, group.name):
            held = (self._holds.parent / "overload-holds" / group.name).exists() or any(
                other != marker for other in marker.parent.glob("*")
            )
            if not held and (group / _FREEZE).exists():
                write_flag(group / _FREEZE, "0")
            marker.unlink(missing_ok=True)
            with suppress(OSError):  # another holder's mark keeps the folder
                marker.parent.rmdir()
