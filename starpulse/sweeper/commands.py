"""A kind or housekeeping step a project declares as a command in its StarPulse config."""

import contextlib
import json
import os
import signal
import subprocess
from functools import partial
from pathlib import Path

from starpulse.event_log.wake import StopEvent
from starpulse.sweeper.passes import Outcome, Stopped


def _end(group: int) -> None:
    with contextlib.suppress(ProcessLookupError):
        os.killpg(group, signal.SIGKILL)


def _run(name: str, command: list[str], base: Path, timeout_s: float, stop: StopEvent) -> str:
    """The stdout of `command` run in `base`, in a process group of its own that a timeout or `stop` kills with every
    child, even one ignoring `SIGTERM`, so a replaced worker's step never runs beside its replacement's. Raises `Stopped` when `stop` cut it short,
    and `RuntimeError` naming `name` when it fails, times out or is not found."""
    try:
        child = subprocess.Popen(
            command, cwd=base, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True
        )
    except OSError as exc:
        raise RuntimeError(f"{name}: {exc}") from exc
    end = partial(_end, child.pid)
    stop.listen(end)
    try:
        if stop.is_set():
            end()
        out, err = child.communicate(timeout=timeout_s)
    except subprocess.TimeoutExpired as exc:
        end()
        child.communicate()
        raise RuntimeError(f"{name}: {exc}") from exc
    finally:
        stop.unlisten(end)
    if stop.is_set():
        raise Stopped(name)
    if child.returncode:
        raise RuntimeError(f"{name}: exit {child.returncode}: {err.strip()[-200:]}")
    return out


def _count(name: str, value: object, key: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise RuntimeError(f"{name}: {key} is not a count: {value!r}")
    return value


class CommandKind:
    """A kind whose `command` prints, on its last line, its corrections as a count (`3`) or as
    `{"corrected": 3, "sampled": 8}`."""

    def __init__(self, name: str, command: list[str], base: Path, timeout_s: float, stop: StopEvent) -> None:
        self.name = name
        self._args = (command, base, timeout_s, stop)

    def run(self) -> Outcome:
        lines = _run(self.name, *self._args).strip().splitlines()
        try:
            printed = json.loads(lines[-1])
        except (IndexError, ValueError):
            raise RuntimeError(f"{self.name}: printed no count") from None
        if isinstance(printed, dict) and "corrected" in printed:
            sampled = printed.get("sampled", 0)
            return Outcome(_count(self.name, printed["corrected"], "corrected"), _count(self.name, sampled, "sampled"))
        return Outcome(_count(self.name, printed, "count"))


#: The most of a housekeeping command's last line its journal line keeps.
_SAID_CHARS = 200


class CommandHousekeeping:
    """A housekeeping step that runs `command` and returns its last output line as what it did; a non-zero exit is its
    failure."""

    def __init__(self, name: str, command: list[str], base: Path, timeout_s: float, stop: StopEvent) -> None:
        self.name = name
        self._args = (command, base, timeout_s, stop)

    def run(self) -> str:
        lines = _run(self.name, *self._args).strip().splitlines()
        return lines[-1].strip()[:_SAID_CHARS] if lines else ""
