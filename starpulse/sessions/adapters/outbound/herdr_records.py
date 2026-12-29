"""A trace span for each command StarPulse sends to herdr, with how many of its commands that herdr was running then.

Each command under way has a mark in a folder beside herdr's socket, so every StarPulse process that calls that herdr
counts the others' commands. A mark is a symbolic link, made whole in one step, whose target says what the command is
for. It is gone when the command ends, and the next command clears one a killed process left.
"""

import json
import logging
import os
import re
import secrets
import subprocess
from collections.abc import Callable
from pathlib import Path

import psutil
from opentelemetry import trace

from starpulse.sessions.ports.multiplexer import CALLED_FOR, MultiplexerError

logger = logging.getLogger(__name__)

_tracer = trace.get_tracer("starpulse")
#: What herdr says when it runs as many commands without a terminal as it allows.
_REFUSAL = "execs are running already"
_EXEC = "exec: "
#: How much of a failure's message a record keeps.
_ERROR_CHARS = 500
#: The task in the name a session is opened under.
_TASK = re.compile(r"starpulse-([A-Z][A-Z0-9]*-\d+)(?:-|$)")


def hc_error(done: subprocess.CompletedProcess[str]) -> tuple[str, str]:
    """The kind and message of a failed `hc` call, else no kind and what it printed."""
    try:
        # the error is the last line: `hc` may warn above it
        error = json.loads(done.stderr.strip().splitlines()[-1])["error"]
        return error["kind"], error["message"]
    except IndexError, ValueError, KeyError, TypeError:
        return "", done.stderr.strip() or f"exit {done.returncode}"


def running_folder(socket: Path) -> Path:
    """Where the marks of the commands sent to the herdr at `socket` are."""
    return socket.with_name(f"{socket.name}.starpulse")


class Recorded:
    """Records the `hc` command run inside it, whose result goes in `done`. A fault in the recording is logged and
    changes nothing for the command."""

    def __init__(self, socket: Path, command: str, purpose: str, name: str = "") -> None:
        self.done: subprocess.CompletedProcess[str] | None = None
        self._command, self._purpose = command, purpose
        self._folder = running_folder(socket)
        self._mark = self._folder / f"{os.getpid()}-{secrets.token_hex(8)}"
        self._others: dict[str, str] | None = None
        task, self._reason = CALLED_FOR.get()
        named = _TASK.match(name)
        self._task = task or (named[1] if named else "")
        self._span: trace.Span = trace.INVALID_SPAN

    def __enter__(self) -> Recorded:
        _kept_apart(self._open_span)
        _kept_apart(self._count)
        return self

    def __exit__(self, _kind: object, error: BaseException | None, _traceback: object) -> None:
        _kept_apart(lambda: self._close_span(error))
        _kept_apart(lambda: self._mark.unlink(missing_ok=True))

    def _open_span(self) -> None:
        self._span = _tracer.start_span(f"herdr {self._command}")

    def _count(self) -> None:
        self._folder.mkdir(exist_ok=True)
        said = ", ".join(filter(None, (self._purpose, self._reason, self._task)))
        self._mark.symlink_to(f"{self._command}: {said}")
        self._others = self._running()

    def _running(self) -> dict[str, str]:
        """The other commands under way, each mark's name to what it says."""
        found = {}
        for mark in self._folder.iterdir():
            if mark == self._mark:
                continue
            try:
                if psutil.pid_exists(int(mark.name.partition("-")[0])):
                    found[mark.name] = str(mark.readlink())
                else:
                    mark.unlink()
            except FileNotFoundError:  # it ended as the folder was read
                continue
        return found

    def _close_span(self, error: BaseException | None) -> None:
        try:
            failure = ""
            if error:  # another error's text may hold the whole command, with what a session was sent
                failure = str(error) if isinstance(error, MultiplexerError) else type(error).__name__
            if self.done is not None and self.done.returncode != 0:
                failure = hc_error(self.done)[1]
            refused = _REFUSAL in failure
            told = {"purpose": self._purpose, "reason": self._reason, "error": failure[:_ERROR_CHARS]}
            for name, value in told.items():
                if value:
                    self._span.set_attribute(f"starpulse.herdr.{name}", value)
            if self._task:
                self._span.set_attribute("starpulse.task", self._task)
            self._span.set_attribute("starpulse.herdr.refused", refused)
            if self._others is None:
                return
            if refused:  # one that began after this one's first look may have taken the last place
                self._others |= self._running()
                self._span.set_attribute("starpulse.herdr.others", sorted(self._others.values()))
            execs = sum(said.startswith(_EXEC) for said in self._others.values()) + (self._command == "exec")
            self._span.set_attribute("starpulse.herdr.running", len(self._others) + 1)
            self._span.set_attribute("starpulse.herdr.execs_running", execs)
        finally:
            self._span.end()


def _kept_apart(step: Callable[[], None]) -> None:
    """Run one `step` of the recording, whose fault is no fault of the command."""
    try:
        step()
    except Exception:
        logger.debug("a herdr command is not fully recorded", exc_info=True)
