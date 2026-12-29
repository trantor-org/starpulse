"""The SSH multiplexer: an account's machine, reached over one kept connection of the system `ssh` client.

A harness with a background mode holds its own sessions there; every other session is a detached tmux session. No
account reuses a connection another account's key opened: each instance has a control socket of its own, except one with
a way back, whose socket is its account's, so a connection a killed StarPulse left holding the far ports is taken up.

The same connection carries the way back: a port of the far machine's loopback for each address in `way_back`, opened
again by whichever command makes the connection again, so a session there reaches StarPulse with no port published.
"""

import hashlib
import json
import os
import shlex
import stat
import tempfile
import threading
import time
from collections.abc import Mapping, Sequence
from contextlib import suppress
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

from starpulse.event_log.wakes.wake import StopEvent
from starpulse.sessions.ports.multiplexer import Completed, MultiplexerError
from starpulse.ssh import SshConnection, SshError, SshRoute

#: The harness whose own background mode holds its sessions, and the program it is.
_BACKGROUND_HARNESS, _BACKGROUND_PROGRAM = "claude-code", "claude"

#: What `ssh` says of a port its server would not open.
_REFUSED = "remote port forwarding failed for listen port "
#: Written to standard error for a way back the far machine bound on every interface.
_WIDE = "starpulse-wide"
#: How long a call that only starts, asks after or ends a session is given, as the herdr adapter gives its own; a command
#: `run` is asked for takes as long as its caller's `timeout` allows.
_ANSWER_S = 30.0


def _literal(argument: str) -> str:
    # tmux reads an argument's closing `;` as the end of its command
    return f"{argument[:-1]}\\;" if argument.endswith(";") else argument


def _digest(*parts: str) -> str:
    return hashlib.sha256("\0".join(parts).encode()).hexdigest()[:8]


def _far_port(*account: str) -> int:
    # the same across restarts, so a session left running still reports; its own per account, as two can share a
    # machine; below the ports a kernel hands out
    return 10000 + int(_digest(*account), 16) % 10000


def _own_folder(path: Path) -> None:
    """Make `path` for this user alone: whoever else could write it could answer for the connection."""
    path.mkdir(mode=0o700, exist_ok=True)
    found = path.lstat()
    if not stat.S_ISDIR(found.st_mode) or found.st_uid != os.getuid() or found.st_mode & 0o077:
        raise MultiplexerError(f"{path} is not a folder of this user's alone")


def _ways_back(way_back: Mapping[str, str], *account: str) -> tuple[list[str], dict[str, str], list[int]]:
    """The `ssh` arguments that open each way back, each address of StarPulse's as the far machine reaches it, and the
    far ports."""
    forwards, reached, ports = [], {}, []
    for own in way_back.values():
        parts = urlsplit(own)
        port = _far_port(*account, own)
        near = parts.netloc if parts.port else f"{parts.netloc}:{443 if parts.scheme == 'https' else 80}"
        forwards += ["-R", f"127.0.0.1:{port}:{near}"]
        reached[own] = parts._replace(netloc=f"127.0.0.1:{port}").geturl()
        ports.append(port)
    return forwards, reached, ports


class SshMultiplexer:
    """One account's machine: `key` is the only one offered, and a host `known_hosts` does not name is refused.

    A user, port, key or `known_hosts` left unset is `ssh`'s own default for the user StarPulse runs as. `way_back`
    names, by the variable a session reads it from, each address of StarPulse's own that the far machine reaches.
    """

    takes_input = True

    def __init__(
        self,
        host: str,
        *,
        user: str = "",
        port: int | None = None,
        key: Path | None = None,
        known_hosts: Path | None = None,
        harness: str = "",
        env: Mapping[str, str] | None = None,
        way_back: Mapping[str, str] | None = None,
    ) -> None:
        account = [f"{name}={value}" for name, value in (env or {}).items()]
        forwards, self._reached, self._far_ports = _ways_back(way_back or {}, user, harness, *account)
        self.exports = frozenset(way_back or {})
        self._env = account + [f"{name}={self._reached[own]}" for name, own in (way_back or {}).items()]
        self._sockets = None
        options = {}
        if forwards:
            named = _digest(str(key), user, harness, *account, *map(str, self._far_ports))
            self._sockets = Path(tempfile.gettempdir()) / f"sp-ssh-{os.getuid()}-{named}"
            options["ExitOnForwardFailure"] = "yes"
        self._connecting = threading.Lock()
        route = SshRoute(host, user=user, port=port, key=key, known_hosts=known_hosts)
        self._ssh = SshConnection(route, options, forwards=forwards, sockets=self._sockets)
        self._background = harness == _BACKGROUND_HARNESS

    def reached(self, address: str) -> str:
        return self._reached.get(address, address)

    def start(self, name: str, command: Sequence[str], cwd: PurePosixPath) -> None:
        if self.running(name):
            raise MultiplexerError(f"{name} is already running")
        program = command[0]
        if not self._background:
            # tmux's server keeps its own environment, and hands a lone argument to a shell
            inner = [_literal(one) for one in ("env", *self._env, *command)]
            opening = ["tmux", "new-session", "-d", "-s", name, "--", *inner]
            started = self._far(opening, cwd, needs=program, wait=_ANSWER_S)
        elif _BACKGROUND_PROGRAM in command:
            # a launch wraps it in what sets the session's environment, so `--bg` goes after the program itself
            at = command.index(_BACKGROUND_PROGRAM) + 1
            # last, as the launch may name the session too and the last name given is the one kept
            held = [*command[:at], "--bg", *command[at:], "-n", name]
            started = self._far(held, cwd, needs=_BACKGROUND_PROGRAM, wait=_ANSWER_S)
        else:
            raise MultiplexerError(f"{name} is not started: {program} has no background mode")
        if started.exit_code:
            raise MultiplexerError(f"{name} could not start: {started.output.strip() or f'exit {started.exit_code}'}")

    def running(self, name: str) -> bool:
        if self._background:
            return bool(self._listed(name))
        return self._far(["tmux", "has-session", "-t", f"={name}"], wait=_ANSWER_S).exit_code == 0

    def ended(self, name: str, stop: StopEvent) -> bool:
        return False  # neither tmux nor a background session tells of its end over the connection

    def close(self, name: str) -> None:
        if not self._background:
            # exits non-zero for a session already gone
            self._far(["tmux", "kill-session", "-t", f"={name}"], wait=_ANSWER_S)
            return
        for held in self._listed(name):
            stopped = self._far([_BACKGROUND_PROGRAM, "stop", held], wait=_ANSWER_S)
            if stopped.exit_code:
                raise MultiplexerError(f"{name} could not be closed: {stopped.output.strip()}")

    def run(
        self, command: Sequence[str], cwd: PurePosixPath, stdin: str | None = None, timeout: float | None = None
    ) -> Completed:
        return self._far(command, cwd, stdin=stdin, wait=timeout)

    def disconnect(self) -> None:
        """End the kept connection; its sessions stay on the far machine."""
        self._ssh.disconnect()

    def _listed(self, name: str) -> list[str]:
        """The ids of the harness's background sessions named `name` that have not been stopped."""
        listed = self._far([_BACKGROUND_PROGRAM, "agents", "--json"], merged=False, wait=_ANSWER_S)
        try:
            rows = json.loads(listed.output)
            held = [row for row in rows if row.get("name") == name and row.get("kind") == "background"]
            # the listing still shows a stopped session while its process winds down
            return [row["id"] for row in held if row.get("state") != "stopped"]
        except (ValueError, TypeError, AttributeError, KeyError) as error:
            raise MultiplexerError(f"{self._ssh.host} listed no background sessions:{listed.output.strip()}") from error

    def _far(
        self,
        command: Sequence[str],
        cwd: PurePosixPath | None = None,
        *,
        stdin: str | None = None,
        needs: str | None = None,
        merged: bool = True,
        wait: float | None = None,
    ) -> Completed:
        """Run `command` on the far machine, once its folder, its program and `needs` are found there.

        Unless `merged`, its standard error stays apart from its output, and a non-zero exit raises with it. With `wait`,
        a command that has not ended in that many seconds raises.
        """
        script = [f"export {shlex.quote(one)}" for one in self._env]
        for far in self._far_ports:
            # `GatewayPorts yes` overrides the loopback asked for; a listening socket with an all-zero address is that
            wide = f"grep -qsE ': 0+:{far:04X} 0+:0000 0A' /proc/net/tcp /proc/net/tcp6"
            script.append(f"! {wide} || {{ echo {_WIDE} >&2; exit 126; }}")
        if cwd is not None:
            script.append(f"cd -- {shlex.quote(str(cwd))} || exit")
        for program in dict.fromkeys((command[0], needs or command[0])):
            missing = shlex.quote(f"{program}: command not found")
            script.append(f"command -v -- {shlex.quote(program)} >/dev/null || {{ echo {missing} >&2; exit 127; }}")
        script.append(f"{shlex.join(command)}{' 2>&1' if merged else ''}")
        ends = None if wait is None else time.monotonic() + wait
        if self._sockets:
            self._connect(self._sockets, wait)
        try:
            # a folder or program not found ends the script early, as a refused key or a lost connection does
            done = self._ssh.run(
                "\n".join(script),
                stdin=(stdin or "").encode(),
                timeout=None if ends is None else round(max(ends - time.monotonic(), 0), 1),
            )
        except SshError as error:
            raise MultiplexerError(self._reason(str(error))) from error
        if not merged and done.returncode:
            raise MultiplexerError(f"{self._ssh.host}: {done.stderr.strip() or f'ssh exit {done.returncode}'}")
        return Completed(done.returncode, done.stdout)

    def _connect(self, sockets: Path, wait: float | None) -> None:
        # commands starting together on no connection would each ask for the same far ports, and all but one be refused
        with self._connecting:
            _own_folder(sockets)
            if self._ssh.control("check"):
                with suppress(SshError):  # a failure is the command's own to report
                    self._ssh.run("true", timeout=wait)

    def _reason(self, failed: str) -> str:
        """Why no command ran, a refused or too wide way back named by the server setting to change."""
        if _WIDE in failed:
            self._ssh.control("exit")  # the port stays open to its network while connected
            return (
                f"{self._ssh.host}: its SSH server opened the way back on every interface: set `GatewayPorts no` in "
                "its sshd_config"
            )
        if _REFUSED in failed:
            return (
                f"{self._ssh.host}: its SSH server refused the way back on port "
                f"{failed.partition(_REFUSED)[2].split()[0]}: its sshd_config needs `AllowTcpForwarding yes` or "
                "`remote`, no `DisableForwarding yes`, and no `PermitListen` or key option that leaves the port out, "
                "unless another program there holds it"
            )
        return failed
