"""`starpulse rehearse --config FILE --database-url URL`: start the real `serve` on a copy of a store and report whether it got ready.

It migrates the store `--database-url` names through the config (`starpulse migrate`), starts `serve` from the same
config on a free loopback port below the kernel's ephemeral range, with TLS, telemetry, adapters, producers and every outbound call off,
and its own NATS server on a scratch port and store (`config.rehearsal`), polls `GET /api/health` until it answers 200 or
`--budget` seconds pass, and kills the server; one still not ready near the end of the budget first logs where its
threads are. It exits 0 only when the server got ready, and otherwise 1 naming
what did not. The store must be a copy: the rehearsal migrates it and `serve` writes to it.
"""

import argparse
import contextlib
import json
import os
import random
import signal
import socket
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Sequence
from pathlib import Path

import psutil
lazy import httpx2

from starpulse.runtime.hold import REHEARSE_ENV, STACKS_ENV

# importing the config module costs most of a second, which the parent pays while `migrate` already runs
lazy from starpulse.runtime.config import load

__all__ = ["stop"]

#: Seconds the whole rehearsal may take unless `--budget` says otherwise.
BUDGET_S = 120.0

#: Seconds between two reads of `/api/health`, and how long a read may take.
POLL_S = 0.1
READ_S = 2.0

#: The share of the budget still left when a server not yet ready logs where its threads are.
STACKS_LEAD = 1 / 6

Command = Callable[[Path, int], list[str]]

#: Ports `free_port` has returned: a server not yet listening still owns its own.
_handed_out: set[int] = set()


def serve_command(config: Path, port: int) -> list[str]:
    """The `serve` a rehearsal starts: loopback only, on `port`."""
    return [sys.executable, "-m", "starpulse", "serve", "--config", str(config), "--host", "127.0.0.1", "--port", str(port)]


def migrate_command(config: Path) -> list[str]:
    return [sys.executable, "-m", "starpulse", "migrate", "--config", str(config)]


def store_url(database_url: str) -> str:
    """`database_url` as a SQLAlchemy URL: a plain path names a SQLite file."""
    return database_url if "://" in database_url else f"sqlite:///{Path(database_url).resolve()}"


def free_port() -> int:
    """A loopback port this process has not drawn before, below the kernel's ephemeral range, which another process's `bind(0)` can take before `serve` binds."""
    while True:
        port = random.randrange(20_000, 32_768)
        if port in _handed_out:
            continue
        with socket.socket() as probe:
            try:
                probe.bind(("127.0.0.1", port))
            except OSError:
                continue
            _handed_out.add(port)
            return port


def read_ready(port: int) -> tuple[int | None, dict | None]:
    """The status and JSON body `/api/health` answers on `port`; `None` status while nothing answers."""
    try:
        reply = httpx2.request("GET", f"http://127.0.0.1:{port}/api/health", timeout=READ_S, follow_redirects=True)
    except httpx2.HTTPError:
        return None, None
    try:
        return reply.status_code, reply.json()
    except ValueError:
        return (None if reply.is_success else reply.status_code), None


def unready(body: dict | None) -> str:
    """The components `/api/health` named as not ready, each with its detail."""
    components = (body or {}).get("components", {})
    return "; ".join(f"{name}: {part['detail']}" for name, part in components.items() if not part["ready"])


def stop(server: subprocess.Popen) -> None:
    """Kill `server` and every process it started: the verdict is already read, so a graceful shutdown only delays it.

    Each worker sits in a session of its own, so they are listed first, with `server` stopped so it starts no more.
    """
    if server.poll() is not None:
        return
    os.kill(server.pid, signal.SIGSTOP)
    try:
        for child in psutil.Process(server.pid).children(recursive=True):
            with contextlib.suppress(psutil.NoSuchProcess):
                child.kill()
    finally:  # a listing that fails must not leave the server stopped and running
        os.killpg(server.pid, signal.SIGKILL)
        server.wait()


def tail(log: Path, lines: int = 15) -> str:
    return "\n".join(log.read_text(errors="replace").splitlines()[-lines:])


def rehearse(
    config: Path,
    database_url: str,
    budget: float = BUDGET_S,
    *,
    serve: Command = serve_command,
    migrate: Callable[[Path], list[str]] = migrate_command,
    poll_s: float = POLL_S,
) -> str | None:
    """`None` when the server got ready within `budget`, else the reason it did not."""
    deadline = time.monotonic() + budget
    with tempfile.TemporaryDirectory(prefix="starpulse-rehearse-") as scratch:
        nats_port = free_port()
        spec = {
            "database_url": store_url(database_url),
            "nats_port": nats_port,  # its own NATS server: the live port and JetStream store stay untouched
            "nats_dir": str(Path(scratch) / "nats"),
        }
        env = {**os.environ, REHEARSE_ENV: json.dumps(spec)}
        log = Path(scratch) / "rehearse.log"
        with log.open("w") as out:
            with subprocess.Popen(migrate(config), env=env, stdout=out, stderr=subprocess.STDOUT) as migrating:
                try:
                    load(config)  # the config as written: the rehearsal's own load drops its outbound keys unchecked
                    migrating.wait(timeout=budget)
                except subprocess.TimeoutExpired:
                    return f"migrate did not finish within {budget:.0f}s\n{tail(log)}"
                finally:
                    migrating.kill()  # a no-op once it has exited
            if migrating.returncode:
                return f"migrate exited {migrating.returncode}\n{tail(log)}"
            port = free_port()
            stacks_after = max(0.0, deadline - time.monotonic() - budget * STACKS_LEAD)
            server = subprocess.Popen(
                serve(config, port),
                env={**env, STACKS_ENV: str(stacks_after)},
                stdout=out,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        try:
            last: tuple[int | None, dict | None] = (None, None)
            while time.monotonic() < deadline:
                if (code := server.poll()) is not None:
                    return f"serve exited {code} before it was ready\n{tail(log)}"
                last = read_ready(port)
                if last[0] == 200:
                    return None
                # adr-exempt: handshake
                time.sleep(poll_s)
            status, body = last
            why = unready(body) or ("nothing answered" if status is None else f"/api/health answered {status}")
            return f"not ready within {budget:.0f}s: {why}\n{tail(log)}"
        finally:
            stop(server)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="starpulse rehearse", description="start serve on a copy of a store and wait for ready")
    parser.add_argument("--config", type=Path, required=True, help="the TOML config the server runs with")
    parser.add_argument("--database-url", required=True, help="the COPY of the store to migrate and serve: a URL or a SQLite file")
    parser.add_argument("--budget", type=float, default=BUDGET_S, help="seconds the whole rehearsal may take; default %(default)s")
    args = parser.parse_args(argv)
    failed = rehearse(
        args.config, args.database_url, args.budget, serve=serve_command, migrate=migrate_command, poll_s=POLL_S
    )
    if failed:
        print(f"rehearse failed: {failed}", file=sys.stderr)
        return 1
    print("rehearse: ready")
    return 0


if __name__ == "__main__":
    sys.exit(main())
