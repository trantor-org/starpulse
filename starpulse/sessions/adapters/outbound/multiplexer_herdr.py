"""The herdr multiplexer: an account's sessions and commands, reached through its herdr socket.

Every call runs the `hc` program pointed at that socket. `hc` starts a herdr of its own when none answers there, so
each call first asks the socket for its version itself. `hc exec` ends a program at 600 s, so a command runs in a
terminal of its own, its input and output in files of a folder on the machine: a terminal has no limit, and a file holds
the bytes as written, standard error in order with standard output.
"""

import base64
import hashlib
import json
import math
import os
import re
import secrets
import socket
import subprocess
import time
from collections.abc import Sequence
from pathlib import Path, PurePosixPath

from starpulse.event_log.wakes.wake import StopEvent
from starpulse.sessions.adapters.outbound.herdr_records import Recorded, hc_error
from starpulse.sessions.ports.multiplexer import Completed, MultiplexerError

#: How the line of an event that says a terminal's program exited closes.
_END = re.compile(rb'"type":"(?:finished|removed)"\}\}\s*$')
#: Seconds herdr may take to answer, on top of a command's own run.
_TIMEOUT_S = 30.0
#: Seconds one wait on a running command lasts before it is asked for again.
_CHECK_IN_S = 600
#: The first herdr that runs a command without a terminal (`hc exec`).
_OLDEST = (0, 1, 6)
#: Refuses a program that is not there before anything is made, then keeps the input in a folder of the command's own.
_PREPARE = (
    'command -v "$0" >/dev/null || { echo "cannot run $0: not found" >&2; exit 127; }; '
    'made=$(mktemp -d) && cat >"$made/in" && echo "$made"'
)
#: The command takes this shell's place, so its terminal ends with the command's exit code or signal.
_REDIRECTED = 'made=$0; exec "$@" <"$made/in" >"$made/out" 2>&1'


def terminal_name(name: str) -> str:
    return name.lower()  # herdr refuses a capital in a terminal's name


def app_labels(terminal: str) -> list[str]:
    """The labels the herdr desktop app files a terminal under, one space per session."""
    ids = {kind: hashlib.sha256(f"{kind}:{terminal}".encode()).hexdigest()[:32] for kind in ("space", "tab")}
    return ["--label", f"herdr.space=sp{ids['space']}", "--label", f"herdr.tab=tb{ids['tab']}"]


class HerdrMultiplexer:
    """Runs sessions and commands on the machine whose herdr serves `socket`."""

    takes_input = True
    exports: frozenset[str] = frozenset()

    def __init__(self, socket_path: Path) -> None:
        self._socket = socket_path

    def start(self, name: str, command: Sequence[str], cwd: PurePosixPath) -> None:
        terminal = terminal_name(name)
        self._open(name, terminal, command, cwd, "--rm", *app_labels(terminal), purpose="start a session")

    def running(self, name: str) -> bool:
        done = self._hc("get", "--json", terminal_name(name), purpose="check a session", name=name)
        if done.returncode == 0:
            return json.loads(done.stdout)["state"] == "live"
        kind, message = hc_error(done)
        if kind == "not_found":
            return False
        raise MultiplexerError(f"herdr could not tell whether {name} runs: {message}")

    def ended(self, name: str, stop: StopEvent) -> bool:
        self._check_herdr()
        follow = ["hc", "events", "--json", "--terminal", terminal_name(name)]
        try:
            # standard error joins the output: `hc` names a terminal that is not there on it
            events = subprocess.Popen(
                follow, env=self._env(), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT
            )
        except OSError as error:
            raise MultiplexerError(f"cannot run `hc`: {error.strerror}") from error
        stop.listen(events.kill)
        try:
            if stop.is_set():
                return False
            for line in events.stdout or ():
                if stop.is_set():
                    break
                if _END.search(line):
                    return True
        finally:
            stop.unlisten(events.kill)
            events.kill()
            events.communicate()
        if stop.is_set():
            return False
        if self.running(name):
            raise MultiplexerError(f"herdr at {self._socket} stopped telling of {name}")
        return True

    def close(self, name: str) -> None:
        done = self._hc("kill", terminal_name(name), purpose="close a session", name=name)
        if done.returncode != 0 and (error := hc_error(done))[0] not in ("not_found", "finished"):
            raise MultiplexerError(f"herdr could not close {name}: {error[1]}")

    def reached(self, address: str) -> str:
        return address

    def run(
        self, command: Sequence[str], cwd: PurePosixPath, stdin: str | None = None, timeout: float | None = None
    ) -> Completed:
        program = command[0]
        prepare = ["sh", "-c", _PREPARE, program]
        made = self._exec(program, prepare, cwd, stdin or "", purpose="prepare a command's files").decode().strip()
        terminal = f"starpulse-run-{secrets.token_hex(6)}"
        try:
            self._open(program, terminal, ["sh", "-c", _REDIRECTED, made, *command], cwd, purpose="start a command")
            code = self._exit_code(program, terminal, timeout)
            # read and removed from `/`: the command may have removed `cwd`
            read = ["cat", f"{made}/out"]
            output = self._exec(program, read, PurePosixPath("/"), purpose="read a command's output")
            return Completed(code, output.decode(errors="replace"))
        finally:
            self._hc("kill", terminal, purpose="end a command")  # still running only when the wait for it failed
            self._hc("rm", terminal, purpose="remove a command's terminal")
            self._exec(program, ["rm", "-rf", made], PurePosixPath("/"), purpose="remove a command's files")

    def _open(
        self, name: str, terminal: str, command: Sequence[str], cwd: PurePosixPath, *flags: str, purpose: str
    ) -> None:
        where = ["--name", terminal, "--cwd", str(cwd)]
        opened = ["--bg", "--json", "--no-parent", "--no-notify", *flags, *where, "--", *command]
        done = self._hc("run", *opened, purpose=purpose, name=name)
        if done.returncode != 0:
            raise MultiplexerError(f"herdr could not start {name}: {hc_error(done)[1]}")

    def _exit_code(self, program: str, terminal: str, timeout: float | None) -> int:
        """Wait for `terminal`'s program to end, for `timeout` seconds where one is given."""
        ends = None if timeout is None else time.monotonic() + timeout
        while True:
            check_in = _CHECK_IN_S if ends is None else max(1, min(_CHECK_IN_S, math.ceil(ends - time.monotonic())))
            flags = ["--json", "--timeout", str(check_in)]
            done = self._hc("wait", *flags, terminal, wait=check_in + _TIMEOUT_S, purpose="wait for a command")
            if done.returncode != 0:
                raise MultiplexerError(f"herdr could not wait for {program}: {hc_error(done)[1]}")
            result = json.loads(done.stdout)
            if result["ended"]:
                break
            if ends is not None and time.monotonic() >= ends:
                raise MultiplexerError(f"{program} had not ended in {timeout:g} s")
        if result["signal"] is not None:
            return -result["signal"]
        if result["exit_code"] is None:
            raise MultiplexerError(f"herdr lost {program} before it ended")
        return result["exit_code"]

    def _exec(
        self, program: str, helper: Sequence[str], cwd: PurePosixPath, stdin: str | None = None, *, purpose: str
    ) -> bytes:
        """The standard output of `helper`, one of the short programs `program` needs around its run."""
        flags = ["--json", "--cwd", str(cwd), *(["-i"] if stdin is not None else [])]
        # `hc exec` ends a program after 60 s unless told otherwise
        done = self._hc("exec", *flags, "--", *helper, stdin=stdin or "", wait=60 + _TIMEOUT_S, purpose=purpose)
        if done.returncode != 0:
            raise MultiplexerError(f"herdr could not run {program}: {hc_error(done)[1]}")
        result = json.loads(done.stdout)
        if result["truncated"]:
            raise MultiplexerError(f"{program} wrote more than herdr keeps of an output")
        if result["code"] != 0:
            reason = base64.b64decode(result["stderr"]).decode(errors="replace").strip()
            raise MultiplexerError(reason or f"herdr could not run {program}: {helper[0]} failed")
        return base64.b64decode(result["stdout"])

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

    def _env(self) -> dict[str, str]:
        # nothing of a herdr terminal StarPulse itself may run in: only the account's socket is reached
        env = {name: value for name, value in os.environ.items() if not name.startswith("HC_")}
        return env | {"HC_SOCKET": str(self._socket)}

    def _hc(
        self, *args: str, stdin: str = "", wait: float = _TIMEOUT_S, purpose: str, name: str = ""
    ) -> subprocess.CompletedProcess[str]:
        """Run `hc` for `purpose`, on the session `name` where it is about one."""
        with Recorded(self._socket, args[0], purpose, name) as record:
            record.done = self._answered(args, stdin, wait)
            return record.done

    def _answered(self, args: Sequence[str], stdin: str, wait: float) -> subprocess.CompletedProcess[str]:
        self._check_herdr()
        try:
            return subprocess.run(
                ["hc", *args],
                env=self._env(),
                input=stdin,
                capture_output=True,
                encoding="utf-8",
                timeout=wait,
                check=False,
            )
        except OSError as error:
            raise MultiplexerError(f"cannot run `hc`: {error.strerror}") from error
        except subprocess.TimeoutExpired as error:
            raise MultiplexerError(f"herdr at {self._socket} did not answer in {wait:.0f} s") from error
