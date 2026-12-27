"""The tmux terminal: each session is a detached tmux session of its own name."""

import subprocess
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from starpulse.contracts.events.adapter_records import StartFailedError
from starpulse.sessions.ports.terminal import ReadsScreen, SendsText


def _literal(argument: str) -> str:
    # tmux reads an argument's closing `;` as the end of its command
    return f"{argument[:-1]}\\;" if argument.endswith(";") else argument


class TmuxTerminal(SendsText, ReadsScreen):
    """Opens, watches and types into detached tmux sessions."""

    automatic = True
    needs: tuple[str, ...] = ("tmux",)

    def __init__(self, run: Callable[..., Any] = subprocess.run) -> None:
        self._run = run

    def start(self, name: str, command: Sequence[str], cwd: Path) -> None:
        done = self._tmux("new-session", "-d", "-s", name, "-c", str(cwd), *map(_literal, command))
        if done.returncode != 0:
            raise StartFailedError(f"tmux could not start {name}: {done.stderr.strip() or f'exit {done.returncode}'}")

    def running(self, name: str) -> bool:
        return self._tmux("has-session", "-t", f"={name}").returncode == 0

    def close(self, name: str) -> None:
        self._tmux("kill-session", "-t", f"={name}")  # exits non-zero for a session already gone

    def send(self, name: str, text: str) -> None:
        self._tmux("send-keys", "-t", f"={name}:", "-l", "--", _literal(text), check=True)
        self._tmux("send-keys", "-t", f"={name}:", "Enter", check=True)

    def screen(self, name: str) -> str:
        return self._tmux("capture-pane", "-p", "-J", "-t", f"={name}:", check=True).stdout

    def _tmux(self, *args: str, check: bool = False) -> Any:
        return self._run(["tmux", *args], capture_output=True, text=True, check=check)
