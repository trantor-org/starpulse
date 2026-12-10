"""The core assembled: the stream's consumers first, then the receiver, so no route accepts a POST no consumer would see."""

import threading
from collections.abc import Sequence

from sqlalchemy import Engine

from starpulse.bridge.intake import Intake
from starpulse.bridge.publisher import Publisher
from starpulse.event_log.wake import StopEvent
from starpulse.intake.consume import Consumer, dead_letters
from starpulse.intake.metrics import Metrics
from starpulse.intake.port import Adapter
from starpulse.intake.receiver import Limits, Receiver, bind, store_readable

__all__ = ["Running", "start"]


class Running:
    """The receiver of `start` and the consumer threads behind it; `stop` ends both and leaves the durable consumers
    on the stream, which a restart takes up again."""

    def __init__(self, receiver: Receiver, stop: StopEvent, threads: list[threading.Thread]) -> None:
        self._receiver, self._stop, self._threads = receiver, stop, threads
        self.port, self.metrics = receiver.port, receiver.metrics

    def stop(self) -> None:
        self._receiver.stop()
        self._stop.set()
        for thread in self._threads:
            thread.join()


def consume(
    url: str, intake: Intake, adapter: Adapter, store: Engine, dead: Publisher, metrics: Metrics, stop: StopEvent
) -> list[threading.Thread]:
    """Enable `adapter`'s consumers on `intake` and run each on a thread until `stop`; raises `Unavailable` when the server does not answer."""
    intake.enable(adapter.name, adapter.consumers)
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
) -> Running:
    """Serve `adapters` at `/ingest/<name>` on `host:port`, publishing to the NATS server at `url` while `store` reads,
    and run each adapter's consumers against `store`. Raises `Unavailable` when the server does not answer."""
    intake, metrics, dead, stop = Intake(url), Metrics(), dead_letters(url), StopEvent()
    threads = [t for adapter in adapters for t in consume(url, intake, adapter, store, dead, metrics, stop)]
    receiver = bind(
        {a.name: a for a in adapters},
        intake,
        lambda: store_readable(store),
        limits or Limits(),
        host=host,
        port=port,
        metrics=metrics,
    )
    return Running(receiver, stop, threads)
