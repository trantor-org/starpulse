"""The receiver: `POST /ingest/<adapter>` checks the adapter's signature and publishes the payload as a CloudEvent.
An adapter whose sender cannot sign, such as Claude Code's OTLP export and hooks, is served by `routes` of its own.

The order is the ADR's: the route, the declared length against the limit, the store (503 while it cannot be read), the
body, the adapter's signature over the raw body (nothing parsed before it matches), the adapter's declaration (an event
type it does not declare is refused, and the body is cut to the paths it keeps), then the publish. The answer is 202
only once the stream acked the message, so a provider's retry covers every outage; a bad signature never reaches the
stream. `GET /metrics` answers the per-adapter series.
"""

import logging
import re
import socket
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Protocol

from prometheus_client import CONTENT_TYPE_LATEST
from sqlalchemy import Engine, text
from sqlalchemy.exc import SQLAlchemyError

from starpulse.event_log.stream import Rejected, Unavailable
from starpulse.intake import envelope
from starpulse.intake.metrics import Metrics
from starpulse.intake.port import Adapter, Delivery, Refusal
from starpulse.metrics.adapters.outbound import sieve

__all__ = ["Limits", "Receiver", "Route", "bind", "store_readable"]

#: A route served beside the adapters' `/ingest` routes, by its method and path: it reads the request and returns the
#: status, content type and body to reply with.
Route = Callable[[BaseHTTPRequestHandler], tuple[int, str, bytes]]

log = logging.getLogger("starpulse.intake")
_ROUTE = re.compile(r"/ingest/([\w-]+)")
_TOKEN = re.compile(r"[\w-]+")


@dataclass(frozen=True)
class Limits:
    max_body_bytes: int = 25 * 1024 * 1024
    """The largest body a POST may declare; over it is a 413 before any byte is read."""
    read_timeout_s: float = 15.0
    """Seconds a request may take to send its declared body, in all and between two reads, before it is dropped."""


class Publishes(Protocol):
    def publish(self, subject: str, body: bytes, msg_id: str) -> object: ...


def store_readable(engine: Engine) -> bool:
    """Whether the store answers a read: the receiver's 503 while it does not."""
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1 FROM sqlite_master LIMIT 1")).all()
    except SQLAlchemyError:
        return False
    return True


class Receiver:
    def __init__(self, server: ThreadingHTTPServer, metrics: Metrics) -> None:
        self._server, self.metrics = server, metrics
        self.port: int = server.server_address[1]
        self._thread: threading.Thread | None = None

    def serve(self) -> None:
        """Accept on the socket, the requests already waiting on it first."""
        self._thread = threading.Thread(target=self._server.serve_forever, name="intake-receiver", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        if self._thread is None:  # `shutdown` would wait forever for a `serve_forever` that never ran
            self._server.server_close()
            return
        self._server.shutdown()
        self._server.server_close()
        self._thread.join()


def _declared(length: str | None, limits: Limits) -> Refusal | None:
    """The refusal for a declared length that is missing, not a number, or over `max_body_bytes`."""
    if length is None or not (length.isascii() and length.isdigit()):
        return Refusal(400, "invalid")
    if len(length) > len(str(limits.max_body_bytes)) or int(length) > limits.max_body_bytes:
        return Refusal(413, "oversize")
    return None


def _checked(outcome: Delivery | Refusal) -> Delivery | Refusal:
    """`outcome`, or a 400 for a delivery with no id or an event type that cannot be a subject token."""
    if isinstance(outcome, Delivery) and not (outcome.id and _TOKEN.fullmatch(outcome.type)):
        return Refusal(400, "invalid")
    return outcome


def _published(intake: Publishes, metrics: Metrics, adapter: Adapter, delivery: Delivery, event: bytes) -> int:
    """The status of publishing `event`, its message id scoped to the adapter so another adapter's equal delivery id is no duplicate: 202 once the stream acked it, 503 while it cannot, 413 over its size limit."""
    try:
        intake.publish(f"intake.{adapter.name}.{delivery.type}", event, f"{adapter.name}/{delivery.id}")
    except Unavailable:
        log.exception("intake: %s delivery %s was not published", adapter.name, delivery.id)
        metrics.request(adapter.name, "unavailable")
        return 503
    except Rejected:
        metrics.request(adapter.name, "oversize")
        return 413
    metrics.request(adapter.name, "accepted")
    return 202


def _read(rfile: Any, length: int, timeout_s: float) -> bytes:
    """`length` bytes, or `TimeoutError` when they take over `timeout_s` in all: a drip of bytes that each beat the
    socket timeout would otherwise hold the thread."""
    deadline = time.monotonic() + timeout_s
    chunks: list[bytes] = []
    while length > 0:
        if time.monotonic() > deadline:
            raise TimeoutError
        chunk = rfile.read1(min(length, 65536))
        if not chunk:
            break
        chunks.append(chunk)
        length -= len(chunk)
    return b"".join(chunks)


def _handler(
    adapters: Mapping[str, Adapter],
    intake: Publishes,
    readable: Callable[[], bool],
    limits: Limits,
    metrics: Metrics,
    routes: Mapping[tuple[str, str], Route],
    exposition: Callable[[], str],
) -> type[BaseHTTPRequestHandler]:
    class Ingest(BaseHTTPRequestHandler):
        #: Keep-alive: every reply sends its length, and one sent before the body was read closes the connection.
        protocol_version = "HTTP/1.1"
        #: A client that declares a body and stops sending it frees its thread when the read times out.
        timeout = limits.read_timeout_s

        def do_GET(self) -> None:
            if served := routes.get(("GET", self.path)):
                return self._reply(*served(self))
            if self.path != "/metrics":
                return self._reply(404)
            self._reply(200, CONTENT_TYPE_LATEST, (metrics.exposition() + exposition()).encode())

        def do_POST(self) -> None:
            if served := routes.get(("POST", self.path)):
                return self._reply(*served(self))
            route = _ROUTE.fullmatch(self.path)
            adapter = adapters.get(route.group(1)) if route else None
            if adapter is None:
                return self._reply(404)
            outcome, body = self._admit(adapter)
            if isinstance(outcome, Refusal):
                metrics.request(adapter.name, outcome.verdict)
                if outcome.verdict == "undeclared":
                    sieve.count(adapter.name, "undeclared", sieve.DROPPED)
                return self._reply(outcome.status)
            try:
                event = envelope.encode(adapter.name, outcome, body, adapter.keeps[outcome.type])
            except ValueError:
                metrics.request(adapter.name, "invalid")
                sieve.count(adapter.name, "invalid", sieve.DROPPED)
                return self._reply(400)
            self._reply(_published(intake, metrics, adapter, outcome, event))

        def _admit(self, adapter: Adapter) -> tuple[Delivery | Refusal, bytes]:
            length = self.headers.get("Content-Length")
            if refusal := _declared(length, limits):
                return refusal, b""
            if not readable():
                return Refusal(503, "unavailable"), b""
            try:
                body = _read(self.rfile, int(length or 0), limits.read_timeout_s)
            except TimeoutError:
                return Refusal(408, "timeout"), b""
            outcome = _checked(adapter.verify(self.headers.get, body))
            if isinstance(outcome, Delivery) and outcome.type not in adapter.keeps:
                return Refusal(400, "undeclared"), body
            return outcome, body

        def _reply(self, status: int, content_type: str = "", body: bytes = b"") -> None:
            self.send_response(status)
            self.send_header("Connection", "close" if status >= 400 else "keep-alive")
            if content_type:
                self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: Any) -> None:
            """Requests are counted at `/metrics`, not logged."""

    return Ingest


class _Held(ThreadingHTTPServer):
    """A receiver on a socket `serve` bound and keeps open: closing it ends this process's copy, and a POST sent before
    the next receiver accepts waits in the socket's backlog."""

    def __init__(self, listening: socket.socket, handler: type[BaseHTTPRequestHandler]) -> None:
        self.address_family = listening.family
        super().__init__(listening.getsockname()[:2], handler, bind_and_activate=False)
        self.socket.close()
        self.socket = listening


def bind(
    adapters: Mapping[str, Adapter],
    intake: Publishes,
    readable: Callable[[], bool],
    limits: Limits,
    *,
    host: str = "127.0.0.1",
    port: int = 0,
    metrics: Metrics | None = None,
    listening: socket.socket | None = None,
    routes: Mapping[tuple[str, str], Route] | None = None,
    exposition: Callable[[], str] = str,
    serving: bool = True,
) -> Receiver:
    """The receiver serving `adapters`, and `routes` beside them, on `listening` when `serve` holds the socket, else on
    `host:port` (0 picks a free one), publishing to `intake` while `readable`. `GET /metrics` answers the per-adapter
    series followed by `exposition()`. With `serving` false it accepts nothing until `Receiver.serve`, so a request waits on
    the socket meanwhile. Raises `OSError` for an address that cannot be bound."""
    metrics = metrics or Metrics()
    handler = _handler(adapters, intake, readable, limits, metrics, routes or {}, exposition)
    server = _Held(listening, handler) if listening is not None else ThreadingHTTPServer((host, port), handler)
    server.daemon_threads = True
    receiver = Receiver(server, metrics)
    if serving:
        receiver.serve()
    return receiver
