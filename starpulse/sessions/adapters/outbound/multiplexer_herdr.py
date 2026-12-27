"""The herdr multiplexer: an account's sessions and commands, reached through its herdr socket.

Every call runs the `hc` program pointed at that socket. `hc` starts a herdr of its own when none answers there, so
each call first asks the socket for its version itself. A command runs under the machine's `sh`, which puts standard
error into the output in the order written: `hc exec` alone answers them apart.
"""

import base64
import hashlib
import json
import os
import socket
import subprocess
from collections.abc import Sequence
from pathlib import Path, PurePosixPath

from starpulse.sessions.ports.multiplexer import Completed, MultiplexerError

#: Seconds herdr may take to answer, on top of a command's own run.
_TIMEOUT_S = 30.0
#: Seconds `hc exec` lets a command run; herdr accepts no more.
_RUN_LIMIT_S = 600
#: The first herdr that runs a command without a terminal (`hc exec`).
_OLDEST = (0, 1, 6)
#: A program that is not there is reported apart, on standard error, before the two are merged.
_MERGED = 'command -v "$0" >/dev/null || { echo "cannot run $0: not found" >&2; exit 127; }; exec "$0" "$@" 2>&1'


def terminal_name(name: str) -> str:
    return name.lower()  # herdr refuses a capital in a terminal's name


def app_labels(terminal: str) -> list[str]:
    """The labels the herdr desktop app files a terminal under, one space per session."""
    ids = {kind: hashlib.sha256(f"{kind}:{terminal}".encode()).hexdigest()[:32] for kind in ("space", "tab")}
    return ["--label", f"herdr.space=sp{ids['space']}", "--label", f"herdr.tab=tb{ids['tab']}"]


def hc_error(done: subprocess.CompletedProcess[str]) -> tuple[str, str]:
    """The kind and message of a failed `hc` call, else no kind and what it printed."""
    try:
        # the error is the last line: `hc` may warn above it
        error = json.loads(done.stderr.strip().splitlines()[-1])["error"]
        return error["kind"], error["message"]
    except IndexError, ValueError, KeyError, TypeError:
        return "", done.stderr.strip() or f"exit {done.returncode}"


class HerdrMultiplexer:
    """Runs sessions and commands on the machine whose herdr serves `socket`."""

    takes_input = True

    def __init__(self, socket_path: Path) -> None:
        self._socket = socket_path

    def start(self, name: str, command: Sequence[str], cwd: PurePosixPath) -> None:
        terminal = terminal_name(name)
        flags = ["--bg", "--json", "--rm", "--no-parent", "--no-notify"]
        where = ["--name", terminal, "--cwd", str(cwd), *app_labels(terminal)]
        done = self._hc("run", *flags, *where, "--", *command)
        if done.returncode != 0:
            raise MultiplexerError(f"herdr could not start {name}: {hc_error(done)[1]}")

    def running(self, name: str) -> bool:
        done = self._hc("get", "--json", terminal_name(name))
        if done.returncode == 0:
            return json.loads(done.stdout)["state"] == "live"
        kind, message = hc_error(done)
        if kind == "not_found":
            return False
        raise MultiplexerError(f"herdr could not tell whether {name} runs: {message}")

    def close(self, name: str) -> None:
        done = self._hc("kill", terminal_name(name))
        if done.returncode != 0 and (error := hc_error(done))[0] not in ("not_found", "finished"):
            raise MultiplexerError(f"herdr could not close {name}: {error[1]}")

    def run(self, command: Sequence[str], cwd: PurePosixPath, stdin: str | None = None) -> Completed:
        flags = ["--json", "--cwd", str(cwd), "--timeout", str(_RUN_LIMIT_S), *(["-i"] if stdin is not None else [])]
        wrapped = ["sh", "-c", _MERGED, *command]
        done = self._hc("exec", *flags, "--", *wrapped, stdin=stdin or "", wait=_RUN_LIMIT_S + _TIMEOUT_S)
        if done.returncode != 0:
            raise MultiplexerError(f"herdr could not run {command[0]}: {hc_error(done)[1]}")
        result = json.loads(done.stdout)
        if result["timed_out"]:
            raise MultiplexerError(f"herdr ended {command[0]} at its limit of {_RUN_LIMIT_S} s")
        if result["truncated"]:
            raise MultiplexerError(f"{command[0]} wrote more than herdr keeps of an output")
        unrun = base64.b64decode(result["stderr"]).decode(errors="replace").strip()
        if result["code"] == 127 and unrun:
            raise MultiplexerError(unrun)
        code = -result["signal"] if result["code"] is None else result["code"]
        return Completed(code, base64.b64decode(result["stdout"]).decode(errors="replace"))

    def _check_herdr(self) -> None:
        """Refuse a socket with no herdr behind it, or too old a herdr, without running `hc`."""
        try:
            with socket.socket(socket.AF_UNIX) as line:
                line.settimeout(_TIMEOUT_S)
                line.connect(str(self._socket))
                line.sendall(b'{"jsonrpc":"2.0","id":1,"method":"server.status"}\n')
                with line.makefile("rb") as answers:
                    version = json.loads(answers.readline())["result"]["version"]
            release = tuple(int(part) for part in version.split("-")[0].split("."))
        except (OSError, ValueError, KeyError, TypeError) as error:
            raise MultiplexerError(f"no herdr answers at {self._socket}: {error}") from error
        if release < _OLDEST:
            oldest = ".".join(map(str, _OLDEST))
            raise MultiplexerError(f"herdr {version} at {self._socket} is too old: update it to {oldest} or newer")

    def _hc(self, *args: str, stdin: str = "", wait: float = _TIMEOUT_S) -> subprocess.CompletedProcess[str]:
        self._check_herdr()
        # nothing of a herdr terminal StarPulse itself may run in: only the account's socket is reached
        env = {name: value for name, value in os.environ.items() if not name.startswith("HC_")}
        env["HC_SOCKET"] = str(self._socket)
        try:
            return subprocess.run(
                ["hc", *args], env=env, input=stdin, capture_output=True, encoding="utf-8", timeout=wait, check=False
            )
        except OSError as error:
            raise MultiplexerError(f"cannot run `hc`: {error.strerror}") from error
        except subprocess.TimeoutExpired as error:
            raise MultiplexerError(f"herdr at {self._socket} did not answer in {wait:.0f} s") from error
