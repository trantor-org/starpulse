"""An SSH server of a test's own, on loopback, that runs each command in a home folder the test fills."""

import os
import pwd
import shutil
import subprocess
import tempfile
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from starpulse.runtime.nats_server.server import listening
from starpulse.ssh import SshRoute
from starpulse.testing import until
from starpulse.testing.server.serve_process import free_port, stop


@dataclass(frozen=True)
class OwnSshd:
    """A running server: `route` reaches it, `home/bin` leads the commands' `PATH`, and `stop` ends its listening."""

    route: SshRoute
    root: Path
    home: Path
    server: subprocess.Popen

    def stop(self) -> None:
        self.server.terminate()
        self.server.wait()


def keypair(path: Path) -> Path:
    """Write a new key without a passphrase to `path`."""
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(path)], check=True)
    return path


@contextmanager
def own_sshd(settings: Mapping[str, str] | None = None) -> Generator[OwnSshd]:
    """Start a server only the key in its `route` opens, and remove its folder and any tmux server afterwards.
    `settings` adds `sshd` settings."""
    root = Path(tempfile.mkdtemp(prefix="sp-far-"))  # short: tmux's socket path has a length limit
    home = root / "home"
    (home / "bin").mkdir(parents=True)
    shell = root / "far-shell"
    shell.write_text(
        f'#!/bin/sh\ncd {home} && HOME={home} TMUX_TMPDIR={root} PATH={home}/bin:$PATH exec sh -c "$SSH_ORIGINAL_COMMAND"\n'
    )
    shell.chmod(0o755)
    host_key, user_key, port = keypair(root / "host_key"), keypair(root / "user_key"), free_port()
    known_hosts = root / "known_hosts"
    known_hosts.write_text(f"[127.0.0.1]:{port} {host_key.with_suffix('.pub').read_text()}")
    program = shutil.which("sshd") or "/usr/sbin/sshd"
    options = {
        "ListenAddress": "127.0.0.1",
        "AuthorizedKeysFile": f"{user_key}.pub",
        "PidFile": f"{root}/sshd.pid",
        "ForceCommand": str(shell),
        "StrictModes": "no",
        "UsePAM": "no",
        **(settings or {}),
    }
    command = [program, "-D", "-e", "-f", "/dev/null", "-p", str(port), "-h", str(host_key)]
    # every process of the server inherits this log: one opening it by path would create it again during the removal
    with (root / "sshd.log").open("ab") as log:
        server = subprocess.Popen(
            [*command, *(f"-o{name}={value}" for name, value in options.items())], stderr=log, start_new_session=True
        )
    try:
        assert until(lambda: listening(port)), (root / "sshd.log").read_text()
        user = pwd.getpwuid(os.getuid()).pw_name
        route = SshRoute("127.0.0.1", user=user, port=port, key=user_key, known_hosts=known_hosts)
        yield OwnSshd(route, root, home, server)
    finally:
        stop(server)  # first, so no command of a connection starts another tmux server or writes in the folder
        # an inherited TMUX names the caller's server, which tmux prefers to the folder
        env = {name: value for name, value in os.environ.items() if name != "TMUX"} | {"TMUX_TMPDIR": str(root)}
        subprocess.run(["tmux", "kill-server"], env=env, capture_output=True)
        shutil.rmtree(root)
