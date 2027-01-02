"""A multiplexer adapter whose machine is this one, for a test of the port's callers."""

import os
import selectors
import signal
import subprocess
import threading
from collections.abc import Sequence
from contextlib import closing
from pathlib import PurePosixPath

from starpulse.event_log.wakes.process_exit import ExitWatch
from starpulse.event_log.wakes.wake import StopEvent
from starpulse.sessions.ports.multiplexer import CALLED_FOR, Completed, MultiplexerError


class StubMultiplexer:
    """Runs each command as a local process; `takes_input=False` stands for an adapter without that extra."""

    def __init__(self, *, takes_input: bool = True) -> None:
        self.takes_input = takes_input
        self.exports: frozenset[str] = frozenset()
        self.project_dir = ""  # where its account says the project is
        self._started: dict[str, subprocess.Popen[bytes]] = {}
        #: The task and reason each command run here was asked for.
        self.ran_for: list[tuple[str, str]] = []

    def start(self, name: str, command: Sequence[str], cwd: PurePosixPath) -> None:
        if self.running(name):
            raise MultiplexerError(f"{name} is already running")
        try:
            self._started[name] = subprocess.Popen(  # noqa: S603 - the test's own command
                command,
                cwd=cwd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except OSError as error:
            raise MultiplexerError(str(error)) from error

    def running(self, name: str) -> bool:
        process = self._started.get(name)
        return process is not None and process.poll() is None

    def ended(self, name: str, stop: StopEvent) -> bool:
        if not self.running(name):
            return True
        with closing(ExitWatch(self._started[name].pid)) as exit_watch, selectors.DefaultSelector() as selector:
            told, over = os.pipe()
            guard, closed = threading.Lock(), False

            def cut() -> None:  # a `set` that copied it before `unlisten` may call it after the close
                with guard:
                    if not closed:
                        os.write(over, b"x")

            stop.listen(cut)
            try:
                selector.register(exit_watch, selectors.EVENT_READ)
                selector.register(told, selectors.EVENT_READ)
                if stop.is_set():
                    return False
                return any(key.fileobj is exit_watch for key, _ in selector.select())
            finally:
                stop.unlisten(cut)
                with guard:
                    closed = True
                    os.close(told)
                    os.close(over)

    def close(self, name: str) -> None:
        if self.running(name):
            process = self._started[name]
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()

    def reached(self, address: str) -> str:
        return address

    def run(
        self, command: Sequence[str], cwd: PurePosixPath, stdin: str | None = None, timeout: float | None = None
    ) -> Completed:
        self.ran_for.append(CALLED_FOR.get())
        if stdin is not None and not self.takes_input:
            raise MultiplexerError(f"{type(self).__name__} takes no input")
        try:
            done = subprocess.run(  # noqa: S603 - the test's own command
                command,
                cwd=cwd,
                input=(stdin or "").encode(),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                timeout=timeout,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise MultiplexerError(str(error)) from error
        return Completed(done.returncode, done.stdout.decode(errors="replace"))


class KeepingMultiplexer(StubMultiplexer):
    """A machine that starts nothing: `opened` keeps each command it was asked to start and its folder, and `names` the
    name of each. Nothing it was asked to start runs."""

    def __init__(self) -> None:
        super().__init__()
        self.names: list[str] = []
        self.opened: list[tuple[list[str], PurePosixPath]] = []

    def start(self, name: str, command: Sequence[str], cwd: PurePosixPath) -> None:
        self.names.append(name)
        self.opened.append((list(command), cwd))


class AwayMultiplexer(StubMultiplexer):
    """A machine that runs no command: it keeps each command's input. `down` is the reason its route answers with, and
    `answer` what a command answers."""

    def __init__(self, down: str = "", answer: Completed = Completed(0, "")) -> None:  # noqa: B008 - frozen
        super().__init__()
        self.down, self.answer = down, answer
        self.inputs: list[str] = []

    def run(
        self, command: Sequence[str], cwd: PurePosixPath, stdin: str | None = None, timeout: float | None = None
    ) -> Completed:
        self.ran_for.append(CALLED_FOR.get())
        if self.down:
            raise MultiplexerError(self.down)
        self.inputs.append(stdin or "")
        return self.answer
