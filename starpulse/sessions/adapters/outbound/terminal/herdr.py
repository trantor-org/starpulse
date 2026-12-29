"""The herdr terminal: each session is a herdr-core (`hc`) terminal of its own name, which the herdr app shows."""

import json
import os
import subprocess
from collections.abc import Sequence
from pathlib import Path

from starpulse.contracts.events.adapter_records import StartFailedError
from starpulse.sessions.adapters.outbound.herdr_records import Recorded, hc_error
from starpulse.sessions.adapters.outbound.multiplexer_herdr import app_labels, terminal_name
from starpulse.sessions.ports.terminal import ReadsScreen, SendsText

#: Seconds an `hc` call may take before its server counts as unreachable.
_TIMEOUT_S = 30.0


class HerdrTerminal(SendsText, ReadsScreen):
    """Opens, watches and types into herdr terminals.

    A call herdr cannot answer raises, so an unreachable server never reads as a session that is not running.
    """

    automatic = True
    needs: tuple[str, ...] = ("hc",)

    def start(self, name: str, command: Sequence[str], cwd: Path) -> None:
        terminal = terminal_name(name)
        flags = ["--bg", "--json", "--rm", "--no-parent", "--no-notify"]
        where = ["--name", terminal, "--cwd", str(cwd), *app_labels(terminal)]
        try:
            done = self._hc("run", *flags, *where, "--", *command, purpose="start a session", name=name)
        except (OSError, subprocess.TimeoutExpired) as exc:
            unanswered = isinstance(exc, subprocess.TimeoutExpired)  # it may still launch
            raise StartFailedError(f"herdr could not start {name}: {exc}", unanswered=unanswered) from exc
        if done.returncode != 0:
            raise StartFailedError(f"herdr could not start {name}: {hc_error(done)[1]}")

    def running(self, name: str) -> bool:
        done = self._hc("get", "--json", terminal_name(name), purpose="check a session", name=name)
        if done.returncode != 0 and hc_error(done)[0] == "not_found":
            return False
        done.check_returncode()
        return json.loads(done.stdout)["state"] == "live"

    def close(self, name: str) -> None:
        done = self._hc("kill", terminal_name(name), purpose="close a session", name=name)
        if done.returncode != 0 and hc_error(done)[0] not in ("not_found", "finished"):
            done.check_returncode()

    def send(self, name: str, text: str) -> None:
        # `--force` types whatever the program is doing
        sent = self._hc("send", "--force", terminal_name(name), "--", text, purpose="type into a session", name=name)
        sent.check_returncode()

    def screen(self, name: str) -> str:
        done = self._hc("read", terminal_name(name), purpose="read a session's screen", name=name)
        done.check_returncode()
        return done.stdout

    def _hc(self, *args: str, purpose: str, name: str) -> subprocess.CompletedProcess[str]:
        with Recorded(_own_socket(), args[0], purpose, name) as record:
            record.done = subprocess.run(["hc", *args], capture_output=True, text=True, check=False, timeout=_TIMEOUT_S)
            return record.done


def _own_socket() -> Path:
    """The socket `hc` reaches when it is told none."""
    folder = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    return Path(os.environ.get("HC_SOCKET") or f"{folder}/herdr-core/default.sock")
