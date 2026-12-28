"""The receiver: `POST /ingest/<adapter>` checks the adapter's signature and publishes the payload as a CloudEvent.
An adapter whose sender cannot sign, such as Claude Code's OTLP export and hooks, is served by `routes` of its own.

The order is the ADR's: the route, the declared length against the limit, the store (503 while it cannot be read), the
body, the adapter's signature over the raw body (nothing parsed before it matches), the adapter's declaration (an event
type it does not declare is refused, and the body is cut to the paths it keeps), then the publish. The answer is 202
only once the stream acked the message, so a provider's retry covers every outage; a bad signature never reaches the
stream. `GET /metrics` answers the per-adapter series.

The process exits right after `Receiver.stop`, which would reset every connection still open, so `stop` first waits for
the requests in hand, and an `/ingest` reply closes its connection: a proxy that kept one would send its next POST to a
process about to exit.
"""

import logging
import re
import socket
import threading
import time
from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Protocol, cast

from prometheus_client import CONTENT_TYPE_LATEST
from sqlalchemy import Engine, text
from sqlalchemy.exc import SQLAlchemyError

from starpulse.event_log.outbox.stream import Rejected, Unavailable
from starpulse.history.adapters.outbound import sieve
from starpulse.intake.receiving import envelope
from starpulse.intake.receiving.metrics import Metrics
from starpulse.intake.receiving.port import Admits, Delivery, Refusal

__all__ = ["Limits", "Receiver", "Route", "bind", "store_readable"]

#: A route served beside the adapters' `/ingest` routes, by its method and path: it reads the request and returns the
#: status, content type and body to reply with.
Route = Callable[[BaseHTTPRequestHandler], tuple[int, str, bytes]]

log = logging.getLogger("starpulse.intake")
_ROUTE = re.compile(r"/ingest/([\w-]+)")
_TOKEN = re.compile(r"[\w-]+")
#: Seconds `Receiver.stop` waits for the requests in hand: inside the supervisor's 10 s grace and GitHub's 10 s.
_DRAIN_S = 5.0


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


def _hang_up(connection: socket.socket) -> None:
    with suppress(OSError):  # its client closed it first
        connection.shutdown(socket.SHUT_RD)


class _Draining(ThreadingHTTPServer):
    """Knows its open connections and which of them wait between two requests, so `drain` ends those at once and waits
    for the rest."""

    daemon_threads = True

    def __init__(self, address: Any, handler: type[BaseHTTPRequestHandler], bind_and_activate: bool = True) -> None:
        self.draining = False
        self._open: set[Any] = set()
        self._idle: set[socket.socket] = set()
        self._changed = threading.Condition()
        super().__init__(address, handler, bind_and_activate)

    def process_request(self, request: Any, client_address: Any) -> None:
        with self._changed:  # on the accepting thread, so a drain that follows `shutdown` misses none
            self._open.add(request)
        super().process_request(request, client_address)

    def shutdown_request(self, request: Any) -> None:
        super().shutdown_request(request)
        with self._changed:
            self._open.discard(request)
            self._idle.discard(request)
            self._changed.notify_all()

    def rest(self, connection: socket.socket) -> None:
        with self._changed:
            self._idle.add(connection)
            if self.draining:
                _hang_up(connection)

    def resume(self, connection: socket.socket) -> None:
        with self._changed:
            self._idle.discard(connection)

    def drain(self) -> None:
        with self._changed:
            if self.draining:  # a worker sets its stop event twice: the bound is one, not one a call
                return
            self.draining = True
            for connection in self._idle:
                _hang_up(connection)
            self._changed.wait_for(lambda: not self._open, _DRAIN_S)


class Receiver:
    def __init__(self, server: _Draining, metrics: Metrics) -> None:
        self._server, self.metrics = server, metrics
        self.port: int = server.server_address[1]
        self._thread: threading.Thread | None = None

    def serve(self) -> None:
        """Accept on the socket, the requests already waiting on it first."""
        self._thread = threading.Thread(target=self._server.serve_forever, name="intake-receiver", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """Stop accepting and return once the requests in hand are answered, or `_DRAIN_S` later."""
        if self._thread is None:  # `shutdown` would wait forever for a `serve_forever` that never ran
            self._server.server_close()
            return
        self._server.shutdown()
        self._server.drain()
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


def _published(intake: Publishes, metrics: Metrics, adapter: Admits, delivery: Delivery, event: bytes) -> int:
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
    adapters: Mapping[str, Admits],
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

        def handle_one_request(self) -> None:
            self._in_request = False
            try:
                super().handle_one_request()
            except ConnectionResetError:
                if self._in_request:
                    raise
                self.close_connection = True  # reset between two requests: the connection's end
            if not self.close_connection:
                cast(_Draining, self.server).rest(self.connection)

        def parse_request(self) -> bool:
            self._in_request = True
            cast(_Draining, self.server).resume(self.connection)
            return super().parse_request()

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

        def _admit(self, adapter: Admits) -> tuple[Delivery | Refusal, bytes]:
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
            close = status >= 400 or self.path.startswith("/ingest/") or cast(_Draining, self.server).draining
            self.send_header("Connection", "close" if close else "keep-alive")
            if content_type:
                self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: Any) -> None:
            """Requests are counted at `/metrics`, not logged."""

    return Ingest


class _Held(_Draining):
    """A receiver on a socket `serve` bound and keeps open: closing it ends this process's copy, and a POST sent before
    the next receiver accepts waits in the socket's backlog."""

    def __init__(self, listening: socket.socket, handler: type[BaseHTTPRequestHandler]) -> None:
        self.address_family = listening.family
        super().__init__(listening.getsockname()[:2], handler, bind_and_activate=False)
        self.socket.close()
        self.socket = listening


def bind(
    adapters: Mapping[str, Admits],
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
    server = _Held(listening, handler) if listening is not None else _Draining((host, port), handler)
    receiver = Receiver(server, metrics)
    if serving:
        receiver.serve()
    return receiver
