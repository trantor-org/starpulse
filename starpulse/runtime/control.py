"""The local control endpoint a running `starpulse serve` offers, and the `starpulse reload` verb that calls it.

The endpoint listens on the fixed loopback port the config names (`reload_port`) and answers `POST /reload` and `POST /hold`
(stop every child until the next reload) to any local caller: it is for one person and their agents on one machine. Nothing is written to disk. `starpulse reload` reads the
same config for the port, so it reaches the supervisor started from that config, even when another config on the machine
names a different port, and finds none when `serve` is not running.
"""

import argparse
import json
import logging
import sys
import threading
import time
import tomllib
import urllib.error
import urllib.request
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Protocol

from starpulse.runtime.hold import DEFAULT_RELOAD_PORT
lazy from starpulse.runtime.closure import ReloadError

logger = logging.getLogger(__name__)

_LOOPBACK = "127.0.0.1"
_TIMEOUT = 120.0  # a reload replaces every child together
NOT_RUNNING, FAILED = 1, 2  # `starpulse reload` exit codes; success is 0
LISTENING = "reload endpoint listening on port"  # logged with the port once a reload can reach this image
_HOLD_TRIES, _HOLD_PAUSE = 15, 1.0  # a re-executing `serve` refuses connections while its children keep serving


class Reloadable(Protocol):
    def reload(self) -> dict[str, Any]: ...

    def hold(self) -> None: ...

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
            if self.path not in ("/reload", "/hold"):
                return self._reply(HTTPStatus.NOT_FOUND, {"error": f"no such endpoint: {self.path}"})
            try:
                if self.path == "/hold":
                    supervisor.hold()
                    return self._reply(HTTPStatus.OK, {"supervisor": "held"})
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
    parser.add_argument("--hold", action="store_true", help="stop every child until the next reload instead")
    args = parser.parse_args(argv)
    verb = "hold" if args.hold else "reload"
    try:
        port = _reload_port(args.config)
    except (OSError, ValueError) as exc:
        sys.stderr.write(f"starpulse reload: {args.config or 'starpulse.toml'}: {exc}\n")
        return FAILED
    return _post(port, verb)


def _reload_port(path: Path | None) -> int:
    # read alone: loading the whole config imports pydantic and SQLAlchemy, a second of a deploy's reload, and the
    # replacement children load and check it whole anyway
    if path is None and Path("starpulse.toml").is_file():  # the file `serve` finds with no --config (`config.discover`)
        path = Path("starpulse.toml")
    raw = tomllib.loads(path.read_text()) if path else {}
    port = raw.get("reload_port", DEFAULT_RELOAD_PORT)
    if type(port) is not int or not 0 < port < 65536:
        raise ValueError(f"reload_port {port!r} is not a port")
    return port


def _post(port: int, verb: str) -> int:
    """Post `verb` to the supervisor on `port`. A hold calls it not running only once the port refused every try: a lost
    or late reply may be a running supervisor's, so it fails."""
    tries = _HOLD_TRIES if verb == "hold" else 1
    try:
        request = urllib.request.Request(f"http://{_LOOPBACK}:{port}/{verb}", method="POST")
        while True:
            try:
                with urllib.request.urlopen(request, timeout=_TIMEOUT) as response:
                    sys.stdout.write(response.read().decode() + "\n")
                return 0
            except urllib.error.URLError as exc:
                tries -= 1
                if tries < 1 or not isinstance(exc.reason, ConnectionRefusedError):
                    raise
                time.sleep(_HOLD_PAUSE)
    except (OSError, ValueError) as exc:
        if isinstance(exc, urllib.error.HTTPError):
            sys.stderr.write(f"starpulse reload: {json.loads(exc.read().decode()).get('error', exc)}\n")
            return FAILED
        if verb == "hold" and not isinstance(getattr(exc, "reason", None), ConnectionRefusedError):
            sys.stderr.write(f"starpulse reload: the supervisor did not answer (127.0.0.1:{port}: {exc})\n")
            return FAILED
        sys.stderr.write(f"starpulse reload: no supervisor is running (127.0.0.1:{port}: {exc})\n")
        return NOT_RUNNING
