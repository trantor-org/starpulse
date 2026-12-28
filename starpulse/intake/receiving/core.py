"""The core assembled: an adapter's consumers first, then its route, so no route accepts a POST no consumer would see.

An adapter change applies at the next start: a disabled adapter opens no route, and `Intake.retire` deletes its consumers."""

import socket
import threading
from collections.abc import Callable, Mapping, Sequence

from sqlalchemy import Engine

from starpulse.bridge.following.intake import Intake
from starpulse.bridge.publishing.publisher import Publisher
from starpulse.event_log.outbox.stream import Unavailable
from starpulse.event_log.wakes.wake import StopEvent
from starpulse.intake.receiving.consume import Consumer, dead_letters
from starpulse.intake.receiving.metrics import Metrics
from starpulse.intake.receiving.port import Adapter
from starpulse.intake.receiving.receiver import Limits, Receiver, Route, bind, store_readable

__all__ = ["Running", "start"]


class Running:
    """The receiver and the consumer threads of the adapters enabled on it; `stop` ends both and leaves the durable
    consumers on the stream, which a restart takes up again."""

    def __init__(self, url: str, store: Engine, receiver: Receiver, intake: Intake, routes: dict[str, Adapter]) -> None:
        self._url, self._store, self._receiver, self.intake, self._routes = url, store, receiver, intake, routes
        self._dead = dead_letters(url)
        self._running: dict[str, tuple[StopEvent, list[threading.Thread]]] = {}
        self._guard = threading.Lock()
        self.port, self.metrics = receiver.port, receiver.metrics

    def enable(self, adapter: Adapter) -> None:
        """Create `adapter`'s consumers, run them, then open its route. An adapter already enabled is replaced: its
        consumer threads are swapped and its durable consumers kept, so no delivery falls in a gap. Raises `Unavailable`
        when the server does not answer and `ValueError` for consumers it refuses, closing the route the replaced consumers
        served."""
        with self._guard:
            self._end(adapter.name)
            stop = StopEvent()
            try:
                threads = consume(self._url, self.intake, adapter, self._store, self._dead, self.metrics, stop)
            except Unavailable, ValueError:
                # its consumers are ended: a route left open would take POSTs nothing reads
                self._routes.pop(adapter.name, None)
                raise
            self._running[adapter.name] = (stop, threads)
            self._routes[adapter.name] = adapter

    def stop(self) -> None:
        self._receiver.stop()
        with self._guard:
            for name in list(self._running):
                self._end(name)

    def _end(self, name: str) -> None:
        stop, threads = self._running.pop(name, (None, []))
        if stop:
            stop.set()
        for thread in threads:
            thread.join()


def consume(
    url: str, intake: Intake, adapter: Adapter, store: Engine, dead: Publisher, metrics: Metrics, stop: StopEvent
) -> list[threading.Thread]:
    """Enable `adapter`'s consumers on `intake` and run each on a thread until `stop`; raises `Unavailable` when the server does not answer.
    An `external` consumer (another process pulls it) is created with them, and no thread runs it."""
    external = getattr(adapter, "external", None)
    if external and (shared := sorted(external.keys() & adapter.consumers.keys())):
        raise ValueError(f"{adapter.name}: external consumers {shared} are also consumers of the adapter")
    intake.enable(adapter.name, {**adapter.consumers, **external} if external else adapter.consumers)
    threads = [
        threading.Thread(
            target=Consumer(Intake(url), dead, adapter, name, store, metrics).run,
            args=(stop,),
            name=f"intake-{adapter.name}-{name}",
            daemon=True,
        )
        for name in adapter.consumers
    ]
    for thread in threads:
        thread.start()
    return threads


def start(
    url: str,
    adapters: Sequence[Adapter],
    store: Engine,
    *,
    host: str = "127.0.0.1",
    port: int = 0,
    limits: Limits | None = None,
    listening: socket.socket | None = None,
    routes: Mapping[tuple[str, str], Route] | None = None,
    exposition: Callable[[], str] = str,
) -> Running:
    """Serve `adapters` at `/ingest/<name>` on `listening` (a socket `serve` holds) or `host:port`, publishing to the NATS server at `url` while `store` reads,
    and run each adapter's consumers against `store`. Nothing is accepted until every adapter's route is open: a request
    that waited on the socket through a worker replacement would otherwise get a 404, which its sender (GitHub) does not
    retry. A `ValueError` for refused consumers opens what was already enabled. `routes` are served beside them, so whoever reads what they publish is enabled before this call, and
    `exposition` is theirs at `GET /metrics`. Raises `Unavailable` when the server does not answer."""
    intake, metrics = Intake(url), Metrics()
    enabled: dict[str, Adapter] = {}
    receiver = bind(
        enabled,
        intake,
        lambda: store_readable(store),
        limits or Limits(),
        host=host,
        port=port,
        metrics=metrics,
        listening=listening,
        routes=routes,
        exposition=exposition,
        serving=False,
    )
    running = Running(url, store, receiver, intake, enabled)
    try:
        for adapter in adapters:
            running.enable(adapter)
    except Unavailable:
        running.stop()
        raise
    except ValueError:
        receiver.serve()  # `routes` and the adapters enabled before the refused one still answer
        raise
    receiver.serve()
    return running
