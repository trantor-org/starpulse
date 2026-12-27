"""The SSH multiplexer: an account's machine, reached over one kept connection of the system `ssh` client.

A harness with a background mode holds its own sessions there; every other session is a detached tmux session. Each
instance has its own control socket, so it never reuses a connection another account's key opened.
"""

import json
import shlex
import shutil
import subprocess
import tempfile
import weakref
from collections.abc import Mapping, Sequence
from pathlib import Path, PurePosixPath

from starpulse.sessions.ports.multiplexer import Completed, MultiplexerError

#: The harness whose own background mode holds its sessions, and the program it is.
_BACKGROUND_HARNESS, _BACKGROUND_PROGRAM = "claude-code", "claude"

#: Written to standard error once a command ends; without it, standard error says why none did.
_ENDED = "starpulse-ended"


def _literal(argument: str) -> str:
    # tmux reads an argument's closing `;` as the end of its command
    return f"{argument[:-1]}\\;" if argument.endswith(";") else argument


def _disconnect(ssh: Sequence[str], host: str, sockets: str) -> None:
    subprocess.run([*ssh, "-O", "exit", "--", host], capture_output=True, check=False)  # noqa: S603 - built here
    shutil.rmtree(sockets, ignore_errors=True)


class SshMultiplexer:
    """One account's machine: `key` is the only one offered, and a host `known_hosts` does not name is refused.

    A user, port, key or `known_hosts` left unset is `ssh`'s own default for the user StarPulse runs as.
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
    ) -> None:
        sockets = tempfile.mkdtemp(prefix="sp-ssh-")
        options = {
            "BatchMode": "yes",  # a refused key fails at once: nothing waits for a password
            "IdentitiesOnly": "yes",
            "LogLevel": "ERROR",
            "ControlMaster": "auto",
            "ControlPersist": "yes",
            "ControlPath": f"{sockets}/%C",
            **({"UserKnownHostsFile": str(known_hosts)} if known_hosts else {}),
        }
        address = {"-i": key, "-p": port, "-l": user}
        self._ssh = [
            "ssh",
            "-F",
            "none",
            *(part for flag, value in address.items() if value for part in (flag, str(value))),
        ]
        self._ssh += [f"-o{name}={value}" for name, value in options.items()]
        self._host = host
        self._background = harness == _BACKGROUND_HARNESS
        self._env = [f"{name}={value}" for name, value in (env or {}).items()]
        self._finalizer = weakref.finalize(self, _disconnect, self._ssh, host, sockets)

    def start(self, name: str, command: Sequence[str], cwd: PurePosixPath) -> None:
        if self.running(name):
            raise MultiplexerError(f"{name} is already running")
        program, *arguments = command
        if not self._background:
            # tmux's server keeps its own environment, and hands a lone argument to a shell
            inner = [_literal(one) for one in ("env", *self._env, *command)]
            started = self._far(["tmux", "new-session", "-d", "-s", name, "--", *inner], cwd, needs=program)
        elif program == _BACKGROUND_PROGRAM:
            started = self._far([program, "--bg", "-n", name, *arguments], cwd)
        else:
            raise MultiplexerError(f"{name} is not started: {program} has no background mode")
        if started.exit_code:
            raise MultiplexerError(f"{name} could not start: {started.output.strip() or f'exit {started.exit_code}'}")

    def running(self, name: str) -> bool:
        if self._background:
            return bool(self._listed(name))
        return self._far(["tmux", "has-session", "-t", f"={name}"]).exit_code == 0

    def close(self, name: str) -> None:
        if not self._background:
            self._far(["tmux", "kill-session", "-t", f"={name}"])  # exits non-zero for a session already gone
            return
        for held in self._listed(name):
            stopped = self._far([_BACKGROUND_PROGRAM, "stop", held])
            if stopped.exit_code:
                raise MultiplexerError(f"{name} could not be closed: {stopped.output.strip()}")

    def run(self, command: Sequence[str], cwd: PurePosixPath, stdin: str | None = None) -> Completed:
        return self._far(command, cwd, stdin=stdin)

    def disconnect(self) -> None:
        """End the kept connection; its sessions stay on the far machine."""
        self._finalizer()

    def _listed(self, name: str) -> list[str]:
        """The ids of the harness's background sessions named `name` that have not been stopped."""
        listed = self._far([_BACKGROUND_PROGRAM, "agents", "--json"], merged=False)
        try:
            rows = json.loads(listed.output)
            held = [row for row in rows if row.get("name") == name and row.get("kind") == "background"]
            # the listing still shows a stopped session while its process winds down
            return [row["id"] for row in held if row.get("state") != "stopped"]
        except (ValueError, TypeError, AttributeError, KeyError) as error:
            raise MultiplexerError(f"{self._host} listed no background sessions: {listed.output.strip()}") from error

    def _far(
        self,
        command: Sequence[str],
        cwd: PurePosixPath | None = None,
        *,
        stdin: str | None = None,
        needs: str | None = None,
        merged: bool = True,
    ) -> Completed:
        """Run `command` on the far machine, once its folder, its program and `needs` are found there.

        Unless `merged`, its standard error stays apart from its output, and a non-zero exit raises with it.
        """
        script = [f"export {shlex.quote(one)}" for one in self._env]
        if cwd is not None:
            script.append(f"cd -- {shlex.quote(str(cwd))} || exit")
        for program in dict.fromkeys((command[0], needs or command[0])):
            missing = shlex.quote(f"{program}: command not found")
            script.append(f"command -v -- {shlex.quote(program)} >/dev/null || {{ echo {missing} >&2; exit 127; }}")
        script.append(f"{shlex.join(command)}{' 2>&1' if merged else ''}")
        script.append(f'ended=$?; echo {_ENDED} >&2; exit "$ended"')
        remote = shlex.join(["sh", "-c", "\n".join(script)])
        done = subprocess.run(  # noqa: S603 - `ssh`, to the configured account, with each argument quoted
            [*self._ssh, "--", self._host, remote], input=(stdin or "").encode(), capture_output=True, check=False
        )
        errors, ended, _ = done.stderr.decode(errors="replace").partition(f"{_ENDED}\n")
        # no mark: a folder or program not found, a refused key, or a connection lost before the command ended
        if not ended or (not merged and done.returncode):
            raise MultiplexerError(f"{self._host}: {errors.strip() or f'ssh exit {done.returncode}'}")
        return Completed(done.returncode, done.stdout.decode(errors="replace"))
