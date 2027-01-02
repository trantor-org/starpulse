"""A machine reached over one kept connection of the system `ssh` client.

Each `SshConnection` has its own control socket, so it never reuses a connection another one's key opened, unless its
caller names a `sockets` folder. A key that is refused and a host `known_hosts` does not name fail at once.
"""

import shlex
import shutil
import subprocess
import tempfile
import weakref
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

#: Written to standard error once a script ends; without it, standard error says why none did.
_ENDED = "starpulse-ended"
#: Seconds a machine gets to answer a new connection, and between the checks that an open one still answers: a command
#: with no time limit of its own fails once these pass rather than wait for ever.
_CONNECT_S = 20
_ALIVE_S = 15
#: The host keys accepted for StarPulse, a file beside its settings: `ssh`'s own is in the passwd home, which a
#: container may lack.
KNOWN_HOSTS = "known_hosts"


def known_hosts_option(path: Path) -> str:
    """The `ssh -o` setting that reads and writes host keys at `path`. Raises `ValueError` for a path `ssh` cannot
    name: it reads `${` as the start of a variable, with no escape, and a line break as the end of the setting."""
    if "${" in str(path) or "\n" in str(path):
        raise ValueError(
            f"ssh cannot name {str(path)!r}: keep StarPulse's settings in a folder with no `${{` or line break in its path"
        )
    quoted = str(path).replace("%", "%%").replace("\\", "\\\\").replace('"', '\\"')
    return f'UserKnownHostsFile="{quoted}"'


class SshError(OSError):
    """The machine was not reached: a script did not run to its end there."""


@dataclass(frozen=True)
class SshRoute:
    """How to reach a machine. A user, port, key or `known_hosts` left unset is `ssh`'s own default for the user
    StarPulse runs as."""

    host: str
    user: str = ""
    port: int | None = None
    key: Path | None = None
    known_hosts: Path | None = None


def _disconnect(ssh: Sequence[str], host: str, sockets: str) -> None:
    subprocess.run([*ssh, "-O", "exit", "--", host], capture_output=True, check=False)  # noqa: S603 - built here
    shutil.rmtree(sockets, ignore_errors=True)


class SshConnection:
    """The connection to `route`'s machine, opened by its first command and kept; `options` adds `ssh` settings and
    `forwards` its port forwarding arguments. `sockets` is the folder of the control socket, which the caller makes, so a
    connection left open there is taken up; without one the folder is this connection's own."""

    def __init__(
        self,
        route: SshRoute,
        options: Mapping[str, str] | None = None,
        *,
        forwards: Sequence[str] = (),
        sockets: Path | None = None,
    ) -> None:
        folder = str(sockets or tempfile.mkdtemp(prefix="sp-ssh-"))
        settings = {
            "BatchMode": "yes",  # a refused key fails at once: nothing waits for a password
            "IdentitiesOnly": "yes",
            "LogLevel": "ERROR",
            "ConnectTimeout": str(_CONNECT_S),
            "ServerAliveInterval": str(_ALIVE_S),
            "ServerAliveCountMax": "4",
            "ControlMaster": "auto",
            "ControlPersist": "yes",
            "ControlPath": f"{folder}/%C",
            **(options or {}),
        }
        address = {"-i": route.key, "-p": route.port, "-l": route.user}
        self.host = route.host
        self._ssh = [
            "ssh",
            "-F",
            "none",
            *(part for flag, value in address.items() if value for part in (flag, str(value))),
            *(f"-o{name}={value}" for name, value in settings.items()),
            *([f"-o{known_hosts_option(route.known_hosts)}"] if route.known_hosts else []),
            *forwards,
        ]
        self._finalizer = weakref.finalize(self, _disconnect, self._ssh, route.host, folder)

    def command(self, script: str) -> list[str]:
        """The argv that runs `script` in `sh` on the machine."""
        return [*self._ssh, "--", self.host, shlex.join(["sh", "-c", script])]

    def run(self, script: str, *, stdin: bytes = b"", timeout: float | None = None) -> subprocess.CompletedProcess[str]:
        """Run `script` on the machine and answer its exit status and output. Raises `SshError` when it did not run to
        its end: the machine or the key was refused, the connection was lost, `timeout` passed, or the script exited
        before its last line."""
        marked = f'{script}\nended=$?; echo {_ENDED} >&2; exit "$ended"'
        try:
            done = subprocess.run(  # noqa: S603 - `ssh`, to the configured machine, with the script quoted
                self.command(marked), input=stdin, capture_output=True, check=False, timeout=timeout
            )
        except subprocess.TimeoutExpired as exc:
            raise SshError(f"{self.host}: no answer in {timeout} s") from exc
        errors, ended, _ = done.stderr.decode(errors="replace").partition(f"{_ENDED}\n")
        if not ended:
            raise SshError(f"{self.host}: {errors.strip() or f'ssh exit {done.returncode}'}")
        return subprocess.CompletedProcess(done.args, done.returncode, done.stdout.decode(errors="replace"), errors)

    def control(self, action: str) -> int:
        """Ask the kept connection to `check` or `exit`, and answer `ssh`'s exit status."""
        asked = [*self._ssh, "-O", action, "--", self.host]
        return subprocess.run(asked, capture_output=True, check=False).returncode  # noqa: S603 - built here

    def disconnect(self) -> None:
        """End the kept connection; what it started on the machine loses its input."""
        self._finalizer()
