"""The herdr terminal: each session is a herdr-core (`hc`) terminal of its own name, which the herdr app shows."""

import hashlib
import json
import subprocess
from collections.abc import Sequence
from pathlib import Path

from starpulse.contracts.events.adapter_records import StartFailedError
from starpulse.sessions.ports.terminal import ReadsScreen, SendsText

#: Seconds an `hc` call may take before its server counts as unreachable.
_TIMEOUT_S = 30.0


def _named(name: str) -> str:
    return name.lower()  # herdr refuses a capital in a terminal's name


def _app_labels(name: str) -> list[str]:
    # the herdr desktop app files a terminal under these, one space per session
    ids = {kind: hashlib.sha256(f"{kind}:{name}".encode()).hexdigest()[:32] for kind in ("space", "tab")}
    return ["--label", f"herdr.space=sp{ids['space']}", "--label", f"herdr.tab=tb{ids['tab']}"]


def _error(done: subprocess.CompletedProcess[str]) -> tuple[str, str]:
    """The kind and message of a failed `hc` call, else no kind and what it printed."""
    try:
        # the error is the last line: `hc` may warn above it
        error = json.loads(done.stderr.strip().splitlines()[-1])["error"]
        return error["kind"], error["message"]
    except IndexError, ValueError, KeyError, TypeError:
        return "", done.stderr.strip() or f"exit {done.returncode}"


class HerdrTerminal(SendsText, ReadsScreen):
    """Opens, watches and types into herdr terminals.

    A call herdr cannot answer raises, so an unreachable server never reads as a session that is not running.
    """

    automatic = True
    needs: tuple[str, ...] = ("hc",)

    def start(self, name: str, command: Sequence[str], cwd: Path) -> None:
        terminal = _named(name)
        flags = ["--bg", "--json", "--rm", "--no-parent", "--no-notify"]
        where = ["--name", terminal, "--cwd", str(cwd), *_app_labels(terminal)]
        try:
            done = self._hc("run", *flags, *where, "--", *command)
        except (OSError, subprocess.TimeoutExpired) as exc:
            unanswered = isinstance(exc, subprocess.TimeoutExpired)  # it may still launch
            raise StartFailedError(f"herdr could not start {name}: {exc}", unanswered=unanswered) from exc
        if done.returncode != 0:
            raise StartFailedError(f"herdr could not start {name}: {_error(done)[1]}")

    def running(self, name: str) -> bool:
        done = self._hc("get", "--json", _named(name))
        if done.returncode != 0 and _error(done)[0] == "not_found":
            return False
        done.check_returncode()
        return json.loads(done.stdout)["state"] == "live"

    def close(self, name: str) -> None:
        done = self._hc("kill", _named(name))
        if done.returncode != 0 and _error(done)[0] not in ("not_found", "finished"):
            done.check_returncode()

    def send(self, name: str, text: str) -> None:
        # `--force` types whatever the program is doing
        self._hc("send", "--force", _named(name), "--", text).check_returncode()

    def screen(self, name: str) -> str:
        done = self._hc("read", _named(name))
        done.check_returncode()
        return done.stdout

    def _hc(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["hc", *args], capture_output=True, text=True, check=False, timeout=_TIMEOUT_S)
