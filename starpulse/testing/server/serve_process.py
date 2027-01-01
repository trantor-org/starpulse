"""The loopback port and the teardown of a `serve` a test or tool starts on a throwaway board."""

import contextlib
import os
import random
import signal
import socket
import subprocess

import psutil

from starpulse.testing import until

__all__ = ["free_port", "stop"]

#: Ports `free_port` has returned: a server not yet listening still owns its own.
_handed_out: set[int] = set()


def free_port() -> int:
    """A loopback port this process has not drawn before, below the kernel's ephemeral range, which another process's `bind(0)` can take before `serve` binds.

    Processes running side by side each set `STARPULSE_PORT_RANGE` (`first-last`) to a share of their own.
    """
    first, last = map(int, os.environ.get("STARPULSE_PORT_RANGE", "20000-32767").split("-"))
    while True:
        port = random.randrange(first, last + 1)
        if port in _handed_out:
            continue
        with socket.socket() as probe:
            try:
                probe.bind(("127.0.0.1", port))
            except OSError:
                continue
            _handed_out.add(port)
            return port


def stop(server: subprocess.Popen) -> None:
    """Kill `server`, started with `start_new_session=True`, and every process it started, without a graceful shutdown.

    Each worker sits in a session of its own, so they are listed first, each stopped before its own children are read so
    none starts more. All have ended on return.
    """
    if server.poll() is not None:
        return
    os.kill(server.pid, signal.SIGSTOP)
    family: list[psutil.Process] = []
    try:
        unread = [psutil.Process(server.pid)]
        while unread:
            with contextlib.suppress(psutil.NoSuchProcess):
                for child in unread.pop().children():
                    with contextlib.suppress(psutil.NoSuchProcess):
                        child.suspend()
                        family.append(child)
                        unread.append(child)
    finally:  # a listing that fails must not leave the server stopped and running
        for child in family:
            with contextlib.suppress(psutil.NoSuchProcess):
                child.kill()
        os.killpg(server.pid, signal.SIGKILL)
        server.wait()
    assert until(lambda: all(map(_ended, family))), "a killed process is still running"


def _ended(process: psutil.Process) -> bool:
    """Whether `process` runs no more; a zombie only waits for its parent to read its status."""
    try:
        return process.status() == psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return True
