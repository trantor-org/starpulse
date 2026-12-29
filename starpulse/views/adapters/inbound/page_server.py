"""The server of the page: Hypercorn serving `PageApp` on one socket, HTTP/1.1 and HTTP/2 on the same port.

A cleartext port answers HTTP/1.1, and HTTP/2 to a client that opens with its preface (prior knowledge) or asks to
upgrade; a TLS port negotiates `h2` or `http/1.1` through ALPN. HTTP/3 comes from a proxy in front.
"""

import asyncio
import contextlib
import logging
import signal
import socket
import ssl
import sys
import threading
import weakref
from collections.abc import Callable
from pathlib import Path

from h2.errors import ErrorCodes
from h2.exceptions import ProtocolError
from hypercorn.asyncio.run import worker_serve
from hypercorn.asyncio.tcp_server import TCPServer
from hypercorn.config import Config, Sockets
from hypercorn.protocol.events import Event as StreamEvent
from hypercorn.protocol.events import StreamClosed
from hypercorn.protocol.h2 import H2Protocol
from hypercorn.utils import wrap_app

from starpulse.views.adapters.inbound.asgi_app import PageApp
from starpulse.views.model.backlog import BACKLOG

logger = logging.getLogger(__name__)


#: The backlog a socket handed in keeps: `starpulse.socket`'s `Backlog=1024`. Hypercorn calls `listen` with its config's
#: backlog on every socket it serves, so a handed socket gets this number, not `BACKLOG`, or the unit's queue shrinks to 128.
INHERITED_BACKLOG = 1024

#: Seconds a stopping server waits for the requests it took, under the 10 s a supervisor allows before it kills a child.
DRAIN_S = 8.0

#: Seconds a thread keeps the GIL before another that waits can ask for it (the interpreter's default is 5 ms). In the
#: API under load, request p95 was 190 ms at 2 ms and 355 ms at 0.1 ms, with no clear delay to page updates. Waits grow
#: with the interval when many threads are CPU-bound.
SWITCH_INTERVAL_S = 0.002

#: Seconds a stopping server keeps a connection it took before the stop that has sent no request yet, under `DRAIN_S`.
FIRST_REQUEST_S = 1.0

#: Seconds a connection has left once the requests are answered and the streams ended, before the server aborts it:
#: over `FIRST_REQUEST_S`, and with `DRAIN_S` under the supervisor's 10 s.
CLOSE_S = 1.5


class _Config(Config):
    connections: weakref.WeakSet[TCPServer]


def _tolerate_tls_close_race() -> None:
    """Make a client's request on a TLS connection the server is closing end that connection quietly.

    Hypercorn's `TCPServer._close` catches no `ssl.SSLError`, so the `APPLICATION_DATA_AFTER_CLOSE_NOTIFY` that
    `wait_closed` raises escapes into the `gather` of `worker_serve`: it aborts the shutdown drain, cancelling every
    connection still answering, and logs a traceback. The request was never taken; nothing is lost by ignoring it."""
    close = TCPServer._close
    if getattr(close, "tolerates_tls_close_race", False):
        return

    async def _close(self: TCPServer) -> None:
        try:
            await close(self)
        except ssl.SSLError as failure:
            if failure.reason != "APPLICATION_DATA_AFTER_CLOSE_NOTIFY":
                raise

    _close.tolerates_tls_close_race = True  # type: ignore[attr-defined]
    TCPServer._close = _close  # type: ignore[method-assign]


def _answer_a_connection_taken_before_the_stop() -> None:
    """Make a connection that has sent no request when the server stops wait `FIRST_REQUEST_S` for it, once per process.

    Hypercorn closes every idle connection as it stops, and a connection is idle from the accept until its first
    request is read: one taken just before a reload's stop, whose request is still on the wire, would be closed
    unanswered. Its first request cancels the wait and is answered; the connection closes after that answer."""
    idle_timeout = TCPServer._idle_timeout
    if getattr(idle_timeout, "waits_for_a_first_request", False):
        return
    asked: weakref.WeakSet[TCPServer] = weakref.WeakSet()

    async def _idle_timeout(self: TCPServer) -> None:
        if self in asked:
            return await idle_timeout(self)
        asked.add(self)
        try:
            await asyncio.wait_for(self.context.terminated.wait(), self.config.keep_alive_timeout)
            # adr-exempt: handshake
            await asyncio.sleep(FIRST_REQUEST_S)
        except TimeoutError:
            pass
        await asyncio.shield(self._initiate_server_close())

    setattr(_idle_timeout, "waits_for_a_first_request", True)  # noqa: B010
    TCPServer._idle_timeout = _idle_timeout  # type: ignore[method-assign]


def _keep_each_connection() -> None:
    """Make each connection of a `_Config` join its `connections`, once per process."""
    run = TCPServer.run
    if getattr(run, "keeps_connections", False):
        return

    async def _run(self: TCPServer) -> None:
        if isinstance(self.config, _Config):
            self.config.connections.add(self)
        await run(self)

    setattr(_run, "keeps_connections", True)  # noqa: B010
    TCPServer.run = _run  # type: ignore[method-assign]


def _reset_an_unfinished_h2_response() -> None:
    """Make an HTTP/2 response the app leaves unfinished reset its stream, once per process.

    Hypercorn closes such a connection on HTTP/1.1, but on HTTP/2 it only forgets the stream, so its client waits for
    good."""
    stream_send = H2Protocol.stream_send
    if getattr(stream_send, "resets_unfinished", False):
        return

    async def _stream_send(self: H2Protocol, event: StreamEvent) -> None:
        # a finished response's buffer is complete, or already gone, by the time its stream is closed
        buffer = self.stream_buffers.get(event.stream_id) if isinstance(event, StreamClosed) else None
        if buffer is not None and not buffer._complete:
            with contextlib.suppress(ProtocolError):  # the client or the connection closed it first
                self.connection.reset_stream(event.stream_id, ErrorCodes.INTERNAL_ERROR)
                await self._flush()
            await buffer.close()  # the send task then drops the stream
            self.priority.unblock(event.stream_id)
        await stream_send(self, event)

    setattr(_stream_send, "resets_unfinished", True)  # noqa: B010
    H2Protocol.stream_send = _stream_send  # type: ignore[method-assign]


class PageServer:
    """Serves `app` on its own thread until `stop`.

    Given `listening`, it serves on that socket with backlog `INHERITED_BACKLOG`, and binds nothing; given
    `tls` (a certificate and its key), it serves TLS on it. `stopping`, when set, is called once as the server stops and
    before its streams end, so a page learns the server is restarting before it loses the stream. `serving`, when
    set, is called once from the loop as the server accepts connections, so what it announces is true.

    A stopping server finishes the requests taken (up to `drain_s` seconds), ends every open stream and closes,
    aborting a connection still open `CLOSE_S` later.
    """

    def __init__(
        self,
        app: PageApp,
        address: tuple[str, int] | None = None,
        listening: socket.socket | None = None,
        tls: tuple[Path, Path] | None = None,
        stopping: Callable[[], None] | None = None,
        drain_s: float = DRAIN_S,
        serving: Callable[[], None] | None = None,
    ) -> None:
        for key, file in zip(("tls_cert", "tls_key"), tls or (), strict=False):
            if not file.is_file():
                raise FileNotFoundError(f"{key} {file} does not exist")
        _tolerate_tls_close_race()
        _answer_a_connection_taken_before_the_stop()
        _reset_an_unfinished_h2_response()
        _keep_each_connection()
        self.app, self.stopping, self.serving, self._drain_s = app, stopping, serving, drain_s
        self.socket = (
            listening if listening is not None else socket.create_server(address or ("127.0.0.1", 0), backlog=BACKLOG)
        )
        # asyncio sets TCP_NODELAY on a connection only when its listener's protocol is TCP, and `socket.create_server`
        # leaves it 0: without this each response's body waits out the client's 40 ms delayed ACK behind its head.
        self.socket.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.server_address = self.socket.getsockname()
        self.server_port: int = self.server_address[1]
        self._config = _Config()
        self._config.backlog = BACKLOG if listening is None else INHERITED_BACKLOG
        # waited only once every connection is closed, so only for an app call whose caller is gone
        self._config.graceful_timeout = 0.2
        self._connections: weakref.WeakSet[TCPServer] = weakref.WeakSet()
        self._config.connections = self._connections
        self._config.accesslog = None
        self._config.errorlog = logging.getLogger("hypercorn.error")
        if tls is not None:
            self._config.certfile, self._config.keyfile = str(tls[0]), str(tls[1])
        self._sockets = Sockets([], [self.socket], []) if tls is None else Sockets([self.socket], [], [])
        #: Whether the Board writer serving this has folded the feed's changes; a serve that holds one sets it.
        self.folded: Callable[[float], bool] = lambda _timeout: True
        self._stopped = threading.Event()
        self._wake: asyncio.Event | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._failure: BaseException | None = None
        self._thread = threading.Thread(
            target=self._run, name="page-server", daemon=True
        )  # its workers are daemons too

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        """Begin stopping; `join` waits for it to finish."""
        self._stopped.set()
        loop, wake = self._loop, self._wake
        if loop is not None and wake is not None:
            with contextlib.suppress(RuntimeError):  # the loop has already closed
                loop.call_soon_threadsafe(wake.set)

    def drain(self, timeout: float) -> bool:
        """Wait up to `timeout` seconds for every request taken to be answered; whether they all were."""
        assert self._loop is not None
        return asyncio.run_coroutine_threadsafe(self.app.drained(timeout), self._loop).result()

    def join(self) -> None:
        self._thread.join()
        if self._failure is not None:
            raise self._failure

    def close(self) -> None:
        """Stop, wait for the server to finish, when it started, and release the socket."""
        self.stop()
        if self._thread.ident is not None:
            self._thread.join()
        self.socket.close()

    def run(self) -> None:
        """Serve until Ctrl-C or `SIGTERM`, then stop."""
        signal.signal(signal.SIGTERM, lambda *_: self.stop())
        self.start()
        try:
            while self._thread.is_alive():
                self._thread.join(0.5)
        except KeyboardInterrupt:
            self.stop()
        self.join()

    def _run(self) -> None:
        sys.setswitchinterval(SWITCH_INTERVAL_S)
        try:
            asyncio.run(self._serve())
        except BaseException as failure:
            self._failure = failure

    async def _serve(self) -> None:
        self._wake = asyncio.Event()
        self._loop = asyncio.get_running_loop()
        if self._stopped.is_set():  # `stop` came before the loop did
            self._wake.set()
        await worker_serve(
            wrap_app(self.app, self._config.wsgi_max_body_size, "asgi"),
            self._config,
            sockets=self._sockets,
            shutdown_trigger=self._wait_and_wind_down,
        )

    async def _wait_and_wind_down(self) -> None:
        assert self._wake is not None
        if self.serving is not None:  # Hypercorn starts this trigger only once every server accepts
            self.serving()
        await self._wake.wait()
        # A socket shared with the next server keeps queueing connections: leave them there, never accept one only to
        # close it unread as the stop completes.
        asyncio.get_running_loop().remove_reader(self.socket.fileno())
        if self.stopping is not None:
            await asyncio.to_thread(self.stopping)
        self.app.begin_stop()
        if not await self.app.drained(self._drain_s):
            waiting = ", ".join(self.app.running)
            logger.warning("stopping with requests still running after %.0f s: %s", self._drain_s, waiting)
        # last, as Hypercorn closes the idle connections on return: a page reconnecting as its stream ends holds no
        # connection to this server, so the next one answers its reads
        await self.app.end_streams()
        # Hypercorn's `wait_closed` lasts as long as any connection does, whatever `graceful_timeout` says
        asyncio.get_running_loop().call_later(CLOSE_S, self._abort_connections)

    def _abort_connections(self) -> None:
        for connection in list(self._connections):
            connection.writer.transport.abort()
