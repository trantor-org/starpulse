"""The local control endpoint a running `starpulse serve` offers, and the `starpulse reload` verb that calls it.

The endpoint listens on the fixed loopback port the config names (`reload_port`) and answers `POST /reload` to any local
caller: it is for one person and their agents on one machine. Nothing is written to disk. `starpulse reload` reads the
same config for the port, so it reaches the supervisor started from that config, even when another config on the machine
names a different port, and finds none when `serve` is not running.
"""

import argparse
import json
import logging
import sys
import threading
import urllib.error
import urllib.request
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Protocol

from starpulse.runtime.closure import ReloadError
from starpulse.runtime.config import ConfigError, load

logger = logging.getLogger(__name__)

_LOOPBACK = "127.0.0.1"
_TIMEOUT = 120.0  # a reload replaces every child together
NOT_RUNNING, FAILED = 1, 2  # `starpulse reload` exit codes; success is 0
LISTENING = "reload endpoint listening on port"  # logged with the port once a reload can reach this image


class Reloadable(Protocol):
    def reload(self) -> dict[str, Any]: ...

    def reexec(self) -> None: ...


class Control:
    """The endpoint of one supervisor: `start` listens on `port`, `stop` closes it."""

    def __init__(self, port: int, supervisor: Reloadable) -> None:
        self._port = port
        self._supervisor = supervisor
        self._httpd: ThreadingHTTPServer | None = None

    def start(self) -> None:
        self._httpd = ThreadingHTTPServer((_LOOPBACK, self._port), _handler(self._supervisor))
        self._httpd.daemon_threads = True
        logger.info("%s %d", LISTENING, self._port)
        threading.Thread(  # `stop` waits out one poll
            target=self._httpd.serve_forever, kwargs={"poll_interval": 0.05}, name="starpulse-control", daemon=True
        ).start()

    def stop(self) -> None:
        httpd, self._httpd = self._httpd, None
        if httpd:
            httpd.shutdown()
            httpd.server_close()


def _handler(supervisor: Reloadable) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            if self.path != "/reload":
                return self._reply(HTTPStatus.NOT_FOUND, {"error": f"no such endpoint: {self.path}"})
            try:
                report = supervisor.reload()
            except ReloadError as exc:
                return self._reply(HTTPStatus.CONFLICT, {"error": str(exc)})
            except Exception as exc:  # noqa: BLE001 - any reload fault is a failed reload, never a dropped connection
                return self._reply(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": f"reload failed: {exc!r}"})
            try:
                self._reply(HTTPStatus.OK, report)
            finally:  # a caller gone under load must not leave the halted supervisor without its children
                if report["supervisor"] == "re-executed":
                    supervisor.reexec()  # after the reply: the caller has its answer before this process is replaced

        def _reply(self, status: HTTPStatus, body: dict[str, Any]) -> None:
            payload = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(payload)
            self.wfile.flush()

        def log_message(self, format: str, *args: Any) -> None:
            pass

    return Handler


def main(argv: list[str]) -> int:
    """`starpulse reload`: ask the running supervisor to replace what changed and print what it did (JSON)."""
    parser = argparse.ArgumentParser(
        prog="starpulse reload",
        description="Replace the serve children whose code changed, reload in place those whose config changed, and "
        "re-execute serve when its own code changed. Prints what each did as JSON.",
    )
    parser.add_argument("--config", type=Path, default=None, help="the config serve was started with")
    args = parser.parse_args(argv)
    try:
        port = load(args.config).reload_port
    except ConfigError as exc:
        sys.stderr.write(f"starpulse reload: {exc}\n")
        return FAILED
    try:
        request = urllib.request.Request(f"http://{_LOOPBACK}:{port}/reload", method="POST")
        with urllib.request.urlopen(request, timeout=_TIMEOUT) as response:
            sys.stdout.write(response.read().decode() + "\n")
    except (OSError, ValueError) as exc:
        if isinstance(exc, urllib.error.HTTPError):
            sys.stderr.write(f"starpulse reload: {json.loads(exc.read().decode()).get('error', exc)}\n")
            return FAILED
        sys.stderr.write(f"starpulse reload: no supervisor is running (127.0.0.1:{port}: {exc})\n")
        return NOT_RUNNING
    return 0
