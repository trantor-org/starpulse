"""A `nats-server` of a test's own, for code that connects to the bridge: with none listening, a connect waits out its
timeout."""

import socket
import subprocess
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

from starpulse.runtime.nats_server.server import ensure_binary, server_command
from starpulse.testing import until

__all__ = ["serving"]


def _listening(port: int) -> bool:
    try:
        socket.create_connection(("127.0.0.1", port), timeout=1).close()
    except OSError:
        return False
    return True


@contextmanager
def serving(store: Path) -> Generator[int]:
    """The port of a server that keeps its JetStream store in `store`, stopped on exit."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    server = subprocess.Popen(
        server_command(ensure_binary(), port, store), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    )
    try:
        if not until(lambda: _listening(port)):
            raise RuntimeError("nats-server never listened")
        yield port
    finally:
        server.terminate()
        server.wait(timeout=10)
