"""The plain terminal: a session is the harness run as this process's child, on its own input and output."""

import subprocess
from collections.abc import Sequence
from pathlib import Path

from starpulse.contracts.events.adapter_records import StartFailedError

#: Seconds a session has to end after it is asked to, before it is killed.
_STOP_TIMEOUT_S = 10.0


class PlainTerminal:
    """Runs a session in the terminal this process sits in, so only a person there can open one."""

    automatic = False
    needs: tuple[str, ...] = ()

    def __init__(self) -> None:
        self._sessions: dict[str, subprocess.Popen[bytes]] = {}

    def start(self, name: str, command: Sequence[str], cwd: Path) -> None:
        if self.running(name):
            raise StartFailedError(f"{name} is already running")
        try:
            self._sessions[name] = subprocess.Popen(list(command), cwd=cwd)
        except OSError as exc:
            raise StartFailedError(f"could not start {name}: {exc}") from exc

    def running(self, name: str) -> bool:
        session = self._sessions.get(name)
        return session is not None and session.poll() is None

    def close(self, name: str) -> None:
        if (session := self._sessions.pop(name, None)) is None:
            return
        session.terminate()
        try:
            session.wait(_STOP_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            session.kill()
            session.wait()
