"""The NATS bridge's server: the official `nats-server` release, checked and run by `serve` as its `nats` child.

`serve` supervises `python -m starpulse.runtime.nats_server`, which fetches the pinned
release's archive for this platform, checks it against the digest pinned in `DIGESTS`, keeps the binary in the user cache
beside the digest it was verified as, and runs it on localhost only with JetStream on. A binary that no longer matches
that digest is refused, never fetched over. The child imports StarPulse only for the interpreter path and the watch on
`serve`'s pipe.
"""

import argparse
import hashlib
import io
import json
import os
import platform
import signal
import socket
import subprocess
import sys
import tarfile
import tempfile
import time
import zipfile
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from starpulse.bridge.subscriptions import Rules
lazy import httpx2

lazy from starpulse.runtime import launch

__all__ = ["BridgeError", "DEFAULT_PORT", "ensure_binary", "server_command"]

#: Names a `nats-server` config file the server also reads (`-c`), for a listener or user an install adds beside the loopback
#: client port, such as a scoped WebSocket listener for a container; the port, address, JetStream and store override it.
CONFIG_ENV = "STARPULSE_NATS_CONFIG"
#: The release `serve` runs; a newer one is a change to this line and to `DIGESTS`.
VERSION = "v2.15.2"
#: The SHA-256 of each archive of `VERSION`, copied from the release's `SHA256SUMS` when the version was set. A digest
#: fetched with the archive from the same host would catch a corrupt download but not a replaced release.
DIGESTS = {
    f"nats-server-{VERSION}-darwin-amd64.tar.gz": "9c45b23c19498692e81cd39c75e8382f0e6ff59c0d5b9470e32fe6640afa4446",
    f"nats-server-{VERSION}-darwin-arm64.tar.gz": "cbd2219d01502c38733485ac684269da585ee479fa3b1377264beecdefdf9e9d",
    f"nats-server-{VERSION}-linux-amd64.tar.gz": "67cb8e10bc6f0c4b47f75a728529a20953dbae2a4f9a4a52ae8517d65ae303ff",
    f"nats-server-{VERSION}-linux-arm64.tar.gz": "bc2c788dcbf2849af749564e06a0d48c19bced851f2d68a2e21c54d078949b28",
    f"nats-server-{VERSION}-windows-amd64.zip": "f6398d5d11093778f870db70242cb50d20a58134c937c805ba8d114e7e398766",
    f"nats-server-{VERSION}-windows-arm64.zip": "0c688b55a074b48289b84edc8b68936421c00cef7bb5ae589ef48e5f8e6a161d",
}
DEFAULT_PORT = 4222
#: Where the store goes when `[bridge] store_dir` names none, beside the config like the history database.
DEFAULT_STORE = "starpulse-nats"
#: The `<board>` of the subjects the bridge publishes when `[bridge] board` names none.
DEFAULT_BOARD = "trantor"
#: The command that resumes an ended session when none is configured; the session id and the events follow it.
DEFAULT_RESUME = ("claude", "--bg", "--resume")
#: The child's name in `serve`'s children, which its log lines and the closure name it by.
CHILD = "nats"
#: Seconds a started server must stay up before it counts as listening: one that dies sooner refused its port or store.
_SETTLE_S = 2.0

_RELEASE = "https://github.com/nats-io/nats-server/releases/download/{version}/{name}"
_SYSTEMS = {"Linux": "linux", "Darwin": "darwin", "Windows": "windows"}
_MACHINES = {
    "x86_64": "amd64",
    "AMD64": "amd64",
    "amd64": "amd64",
    "aarch64": "arm64",
    "arm64": "arm64",
    "ARM64": "arm64",
}


class BridgeError(RuntimeError):
    """The server cannot be fetched, verified or placed; the child exits naming why."""


@dataclass(frozen=True)
class Bridge:
    """The `[bridge]` table. NATS is required: a rehearsal starts its own server on a scratch port and store directory."""

    port: int = DEFAULT_PORT
    store_dir: str | None = None
    board: str = DEFAULT_BOARD
    subscriptions: Mapping[str, Rules] = field(default_factory=dict)
    """The subjects a session of each task kind subscribes to, by event: `[bridge.subscriptions.<kind>]`."""
    resume: tuple[str, ...] = DEFAULT_RESUME
    """The command that resumes an ended session; the session id and the events follow it."""
    sessions_dir: str | None = None
    """Where session inboxes are registered, instead of beside the config: `[bridge] sessions_dir`."""
    incident_requires: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    """Each incident topic an open may post to, `[bridge.topics.<topic>]`, and the ref kinds its opens must cite
    (`requires`); an open of a topic not here is refused."""
    quiet_moves: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    """The writers whose moves into each lane are acked without notifying the session: `[bridge] quiet_moves`."""
    end: tuple[str, ...] = ()
    """The command run with a task's id when it moves to a lane that ends its session; empty runs none."""
    end_lanes: frozenset[str] = frozenset()
    """The lanes a task's move into runs `end`: `[bridge] end_lanes`."""
    pause: tuple[str, ...] = ()
    """The command a policy's `pause_session` runs with a task's id; empty means the host cannot pause."""
    unpause: tuple[str, ...] = ()
    """The command a policy's `resume_session` runs with a task's id."""
    restart: tuple[str, ...] = ()
    """The command run with a task's id to restart its live session when the MCP tools it listed at its start are no
    longer the ones the service serves; empty restarts none."""
    mcp_listen_port: int | None = None
    """The loopback port of the `mcp-listen` child that holds sessions' listen streams; None starts none."""
    github_listen_port: int | None = None
    """The port of the `github-listen` child that holds GitHub's deliveries through a migrate hold; None starts none."""


def asset_name(system: str, machine: str) -> str:
    """The release archive for `platform.system()` and `platform.machine()`."""
    os_name, arch = _SYSTEMS.get(system), _MACHINES.get(machine)
    if os_name is None or arch is None:
        raise BridgeError(f"nats-server {VERSION} has no release for {system} {machine}")
    return f"nats-server-{VERSION}-{os_name}-{arch}.{'zip' if os_name == 'windows' else 'tar.gz'}"


def cache_root(system: str | None = None) -> Path:
    """The user cache directory of `system`, where the verified binary is kept."""
    home = Path.home()
    match system or platform.system():
        case "Windows":
            return Path(os.environ.get("LOCALAPPDATA") or home / "AppData" / "Local") / "starpulse"
        case "Darwin":
            return home / "Library" / "Caches" / "starpulse"
        case _:
            return Path(os.environ.get("XDG_CACHE_HOME") or home / ".cache") / "starpulse"


def _download(url: str) -> bytes:
    try:
        return httpx2.request("GET", url, timeout=120, follow_redirects=True).raise_for_status().content
    except httpx2.HTTPError as exc:  # `main` and the supervisor refuse the start on `OSError`
        raise OSError(str(exc)) from exc


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _extract(archive: bytes, name: str) -> bytes:
    """The server binary inside the release archive `name`."""
    binary = "nats-server.exe" if name.endswith(".zip") else "nats-server"
    if name.endswith(".zip"):
        with zipfile.ZipFile(io.BytesIO(archive)) as zipped:
            member = next(m for m in zipped.namelist() if m.rsplit("/", 1)[-1] == binary)
            return zipped.read(member)
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tarred:
        member = next(m for m in tarred.getmembers() if m.isfile() and m.name.rsplit("/", 1)[-1] == binary)
        return tarred.extractfile(member).read()  # type: ignore[union-attr]


def ensure_binary(
    *,
    fetch: Callable[[str], bytes] | None = None,
    cache: Path | None = None,
    system: str | None = None,
    machine: str | None = None,
) -> Path:
    """The verified `nats-server` binary: the cached one when it still matches the digest it was verified as, else the
    release's, fetched and checked against its pinned checksum. A mismatch raises `BridgeError`; nothing is kept."""
    fetch = fetch or _download
    system = system or platform.system()
    name = asset_name(system, machine or platform.machine())
    if (pinned := DIGESTS.get(name)) is None:
        raise BridgeError(f"nats-server {VERSION} has no pinned checksum for {name}")
    folder = (cache or cache_root(system)) / "nats-server" / VERSION
    binary = folder / ("nats-server.exe" if system == "Windows" else "nats-server")
    sidecar = binary.with_name(binary.name + ".sha256")
    if binary.exists() and sidecar.exists():
        actual, verified = _sha256(binary.read_bytes()), sidecar.read_text().strip()
        if actual != verified:
            raise BridgeError(f"{binary}: sha256 {actual} is not the {verified} it was verified as")
        return binary
    archive = fetch(_RELEASE.format(version=VERSION, name=name))
    if (actual := _sha256(archive)) != pinned:
        raise BridgeError(f"{name}: sha256 {actual} is not the pinned {pinned}")
    content = _extract(archive, name)
    folder.mkdir(parents=True, exist_ok=True)
    _put(binary, content, 0o755)
    _put(sidecar, f"{_sha256(content)}\n".encode(), 0o644)
    return binary


def _put(path: Path, content: bytes, mode: int) -> None:
    """`content` at `path` in one rename, so a start running beside this one reads all of it or none."""
    handle, name = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".partial")
    partial = Path(name)
    try:
        with os.fdopen(handle, "wb") as out:  # private to this fetch, closed before the replace
            out.write(content)
        partial.chmod(mode)
    except BaseException:
        partial.unlink(missing_ok=True)
        raise
    partial.replace(path)


def server_command(binary: Path, port: int, store_dir: Path, config_file: Path | None = None) -> list[str]:
    """`nats-server` with its client port on localhost only, JetStream on, its store in `store_dir`, and the listeners and
    users `config_file` adds; its flags override what the file says of them."""
    extra = ["-c", str(config_file)] if config_file else []
    return [str(binary), "-a", "127.0.0.1", "-p", str(port), "-js", "-sd", str(store_dir), *extra]


def bridge_commands(config: object, config_path: Path | None) -> dict[str, list[str]]:
    """The `nats` child `serve` supervises."""
    bridge: Bridge = config.bridge  # type: ignore[attr-defined]
    base = config_path.parent if config_path else Path.cwd()
    store = Path(bridge.store_dir) if bridge.store_dir else base / DEFAULT_STORE

    return {CHILD: [launch.interpreter(), "-m", __name__, "--port", str(bridge.port), "--store-dir", str(store)]}


def runs_on(command: Sequence[str]) -> str:
    """A digest of what the `nats` child `command` starts runs on: the pinned server version, the child's flags and the
    config file the server reads. A reload keeps the running server while this is unchanged. The interpreter is left
    out, as each release has its own."""
    config_file = os.environ.get(CONFIG_ENV)
    read = Path(config_file).read_bytes() if config_file and Path(config_file).is_file() else b""
    return hashlib.sha256(json.dumps([VERSION, *command[1:]]).encode() + read).hexdigest()


@contextmanager
def reachable(port: int, store_dir: Path) -> Iterator[None]:
    """Hold a `nats-server` on `port` for the block: the one already listening (`serve`'s), else one this starts on
    `store_dir` and stops after, for a run (`starpulse migrate`) that needs the stream before `serve` is up."""
    if listening(port):
        yield
        return
    store_dir.mkdir(parents=True, exist_ok=True)
    config_file = os.environ.get(CONFIG_ENV)
    child = subprocess.Popen(  # the server itself, so stopping the child stops it on every platform
        server_command(ensure_binary(), port, store_dir, Path(config_file) if config_file else None),
        stdin=subprocess.DEVNULL,
        preexec_fn=_die_with_parent if sys.platform == "linux" else None,
    )
    try:
        deadline = time.monotonic() + _SETTLE_S * 5
        while not listening(port):
            if child.poll() is not None or time.monotonic() > deadline:
                raise BridgeError(f"no nats-server answered on port {port}")
            time.sleep(0.1)  # adr-exempt: retry
        yield
    finally:
        child.terminate()
        child.wait()


def listening(port: int) -> bool:
    with socket.socket() as probe:
        probe.settimeout(0.5)
        return probe.connect_ex(("127.0.0.1", port)) == 0


def _die_with_parent() -> None:  # pragma: no cover - runs in the forked child
    """Linux: the server gets `SIGTERM` when this launcher dies, even by `SIGKILL`, so none outlives it holding the port."""
    if sys.platform == "linux":
        import ctypes  # noqa: PLC0415

        ctypes.CDLL(None).prctl(1, signal.SIGTERM)  # PR_SET_PDEATHSIG


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="nats_server", description="Run the verified nats-server for `serve`.")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--store-dir", type=Path, required=True)
    parser.add_argument(
        "--config-file",
        type=Path,
        default=os.environ.get(CONFIG_ENV) or None,
        help=f"a nats-server config read beside the flags (default: ${CONFIG_ENV})",
    )
    args = parser.parse_args(argv)
    try:
        binary = ensure_binary()
    except (BridgeError, OSError) as exc:
        parser.exit(os.EX_CONFIG, f"nats-server not started: {exc}\n")
    args.store_dir.mkdir(parents=True, exist_ok=True)
    process = subprocess.Popen(
        server_command(binary, args.port, args.store_dir, args.config_file),
        stdin=subprocess.DEVNULL,
        preexec_fn=_die_with_parent if sys.platform == "linux" else None,
    )
    from starpulse.runtime.hold import watch_supervisor  # noqa: PLC0415 - ends this process when `serve` dies

    try:
        code = process.wait(timeout=_SETTLE_S)
    except subprocess.TimeoutExpired:
        pass
    else:  # it never listened, such as a port another server holds
        parser.exit(os.EX_CONFIG, f"nats-server exited at once (code {code}): is port {args.port} taken?\n")
    signal.signal(signal.SIGTERM, lambda *_: process.terminate())
    watch_supervisor()
    sys.exit(process.wait() or 0)


if __name__ == "__main__":
    main()
