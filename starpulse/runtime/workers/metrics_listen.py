"""The `contexts` worker's `/metrics`: the series it counts, the figures it draws and its process gauges, on the socket
`serve` holds for it.

A standby replacement starts to answer once its predecessor has ended (`go`), so a scrape made while one worker takes
over from another waits in the socket's backlog and is answered by the new one."""

import logging
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from prometheus_client import CONTENT_TYPE_LATEST

from starpulse.event_log.metrics import series
from starpulse.event_log.wakes.wake import StopEvent
from starpulse.runtime.serving.listen import bound_to, handed_socket
from starpulse.views.adapters.outbound.process_metrics import process_gauges

__all__ = ["start"]

logger = logging.getLogger(__name__)

#: Seconds between tries while the address is taken.
_RETRY_S = 2.0


class _Metrics(BaseHTTPRequestHandler):
    timeout = 10.0

    def do_GET(self) -> None:
        if self.path != "/metrics":
            self.send_error(404)
            return
        body = (series.exposition() + process_gauges()).encode()
        self.send_response(200)
        self.send_header("Content-Type", CONTENT_TYPE_LATEST)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: Any) -> None:
        """A scrape every few seconds is not logged."""


def _bound(address: tuple[str, int], listening: socket.socket | None) -> ThreadingHTTPServer:
    if listening is None:
        return ThreadingHTTPServer(address, _Metrics)
    server = ThreadingHTTPServer(listening.getsockname()[:2], _Metrics, bind_and_activate=False)
    server.socket.close()
    server.socket = listening
    return server


def start(address: tuple[str, int], stop: StopEvent, fd_env: str, go: threading.Event | None) -> threading.Thread:
    """Answer `/metrics` on the socket `serve` handed down under `fd_env` when it holds it for `address`, else on
    `address`, from `go` on a standby and at once otherwise, until `stop` is set. An address still taken is tried again
    every `_RETRY_S`. The caller joins the returned thread before it exits: it ends once every request it accepted has
    its answer."""
    listening = handed_socket(fd_env)
    if listening is not None and not bound_to(listening, *address):
        listening.close()  # held for an address the config no longer names
        listening = None

    def serve() -> None:
        if go is not None:
            go.wait()
        while not stop.is_set():
            try:
                server = _bound(address, listening)
            except OSError as exc:
                logger.warning("metrics: %s:%s is not open yet (%s); trying again in %.0f s", *address, exc, _RETRY_S)
                stop.wait(_RETRY_S)
                continue
            server.daemon_threads = False  # so `server_close` waits for the requests still being answered
            threading.Thread(target=server.serve_forever, name="metrics-accept", daemon=True).start()
            stop.wait()
            server.shutdown()
            server.server_close()
            return

    thread = threading.Thread(target=serve, name="metrics-listen", daemon=True)
    thread.start()
    return thread
