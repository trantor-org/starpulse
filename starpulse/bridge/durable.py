"""The one place a StarPulse JetStream consumer, and a stream that keeps a message only while one wants it, is configured.

A consumer acknowledges each message explicitly, after its own write commits, so a crash redelivers rather than loses.
The stream keeps a message until every consumer filtering its subject acked it (interest retention): a message no
consumer filters is dropped on publish, so a consumer is created before the first publish. `MaxAge` is the backstop for
a consumer that never acks. `lag` is what a consumer has not yet acked, aged from no earlier than the consumer's creation.
"""

import asyncio
import contextlib
import logging
import queue
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import replace
from typing import Any, TypeVar

from nats.errors import Error as NatsError
from nats.errors import MaxPayloadError
from nats.js.api import AckPolicy, ConsumerConfig, DeliverPolicy, RetentionPolicy, StorageType, StreamConfig
from nats.js.errors import NotFoundError

from starpulse.bridge.publisher import Publisher, Unavailable, delete_consumers
from starpulse.event_log.readers import DURABLE, RETIRED
from starpulse.event_log.stream import SUBJECT_PREFIX, Inbox, Lag, Received, Rejected, subject_of
from starpulse.event_log.wake import RETRY_DELAY

logger = logging.getLogger(__name__)

T = TypeVar("T")
#: Seconds a message waits for a consumer that never acks before the stream drops it.
MAX_AGE_S = 3 * 24 * 3600.0


def stream_config(name: str, subjects: Sequence[str]) -> StreamConfig:
    return StreamConfig(
        name=name,
        subjects=list(subjects),
        retention=RetentionPolicy.INTEREST,
        storage=StorageType.FILE,
        max_age=MAX_AGE_S,
    )


def consumer_config(
    name: str,
    filters: Sequence[str],
    *,
    deliver_policy: DeliverPolicy = DeliverPolicy.ALL,
    metadata: Mapping[str, str] | None = None,
    ack_wait: float | None = None,
) -> ConsumerConfig:
    """A durable consumer of `filters` that acks each message explicitly; an empty filter would mean every subject."""
    return ConsumerConfig(
        durable_name=name,
        filter_subjects=list(filters),
        deliver_policy=deliver_policy,
        ack_policy=AckPolicy.EXPLICIT,
        metadata=dict(metadata) if metadata else None,
        ack_wait=ack_wait,
    )


async def lag(js, stream: str, name: str) -> Lag:
    """Messages `name` has not acked (not yet delivered or delivered and unacked) and the age of the oldest."""
    try:
        info = await js.consumer_info(stream, name)
    except NotFoundError:
        return Lag(0, 0.0)
    pending = info.num_pending + info.num_ack_pending
    if not pending:
        return Lag(0, 0.0)
    first = info.ack_floor.stream_seq + 1
    oldest = time.time()
    for subject in info.config.filter_subjects or [">"]:
        try:
            raw = await js.get_msg(stream, seq=first, subject=subject, next=True)
        except NotFoundError:
            continue
        if raw.time is not None:
            oldest = min(oldest, raw.time.timestamp())
    # A consumer created after a message was published has not held it since then.
    return Lag(pending, time.time() - max(oldest, info.created.timestamp()))


async def _add(js, stream: str, configs: Sequence[ConsumerConfig]) -> None:
    for config in configs:
        await js.add_consumer(stream, config=config)


#: How long a reader may hold a delivered message before the stream delivers it again, in seconds.
READER_ACK_WAIT_S = 300.0
#: How many messages a reader's consumer fetches at once, and how long the server holds the request open for the first.
_FETCH = 500
_FETCH_WAIT_S = 30.0
#: How long a live reader's consumer survives with no fetch, in seconds, when its reader died without deleting it.
_LIVE_IDLE_S = 120.0


class _Inbox:
    """The messages a consumer's pump fetched, handed to one reader thread in order."""

    def __init__(self, release: Callable[[], None]) -> None:
        self._messages: queue.SimpleQueue[Received | None] = queue.SimpleQueue()
        self._release, self.closed = release, False

    def put(self, received: Received) -> None:
        self._messages.put(received)

    def get(self, wait: bool = True) -> Received | None:
        if self.closed:
            return None
        try:
            return self._messages.get(block=wait)
        except queue.Empty:
            return None

    def close(self) -> None:
        if not self.closed:
            self.closed = True
            self._messages.put(None)  # wakes a reader blocked in `get`
            self._release()


class JetStreamStream:
    """The `Stream` port over a JetStream stream of `stream_config`, with `consumers` created before the first publish."""

    def __init__(
        self,
        url: str,
        name: str,
        subjects: Sequence[str],
        consumers: Sequence[ConsumerConfig] = (),
        retired: Sequence[str] = (),
    ) -> None:
        self._name, self._consumers = name, list(consumers)
        self._link = Publisher(
            url,
            name,
            list(subjects),
            config=stream_config(name, subjects),
            consumers=self._consumers,
            retired=retired,
        )

    def publish(self, subject: str, body: bytes, msg_id: str) -> bool:
        try:
            return not self._link.publish(subject, body, msg_id).duplicate
        except MaxPayloadError as exc:
            raise Rejected(str(exc)) from exc

    def publish_all(self, messages: Sequence[tuple[str, bytes, str]], acked: Callable[[int, bool], None]) -> None:
        try:
            self._link.publish_all(messages, lambda n, ack: acked(n, not ack.duplicate))
        except MaxPayloadError as exc:
            raise Rejected(str(exc)) from exc

    def add(self, configs: Sequence[ConsumerConfig]) -> None:
        """Create `configs` now and again whenever the stream is declared; raises `Unavailable` when the server does not answer."""
        names = [config.durable_name for config in configs]
        self._consumers[:] = [c for c in self._consumers if c.durable_name not in names] + list(configs)
        self._link.run(lambda js: _add(js, self._name, configs))

    def remove(self, names: Sequence[str]) -> None:
        self._link.run(lambda js: delete_consumers(js, self._name, names))
        self._consumers[:] = [config for config in self._consumers if config.durable_name not in names]

    def run(self, operation: Callable[[Any], Awaitable[T]]) -> T:
        """Run `operation(jetstream)` on this stream's connection; raises `Unavailable` when the server does not answer."""
        return self._link.run(operation)

    def subscribe(self, consumer: str, filters: Sequence[str], *, live: bool = False) -> Inbox:
        """The inbox of a pump that fetches `consumer`'s messages: the durable consumer declared with the stream, or a
        consumer of its own that starts at the newest message once this returns, and is deleted with the inbox."""
        name = f"{consumer}-live-{uuid.uuid4().hex[:12]}" if live else consumer

        async def create(js) -> None:
            config = consumer_config(name, filters, deliver_policy=DeliverPolicy.NEW, ack_wait=READER_ACK_WAIT_S)
            await js.add_consumer(self._name, config=replace(config, inactive_threshold=_LIVE_IDLE_S))

        async def delete(js) -> None:
            with contextlib.suppress(NotFoundError):
                await js.delete_consumer(self._name, name)

        if live:
            self._link.run(create)
        pump = None

        def release() -> None:
            if pump:
                pump.cancel()
            if live:
                try:
                    self._link.run(delete)
                except Unavailable:
                    logger.warning("consumer %s: not deleted, the server drops it when idle", name)

        inbox = _Inbox(release)
        pump = self._link.spawn(self._pump(inbox, name, create if live else None))
        return inbox

    async def _pump(self, inbox: _Inbox, name: str, create: Callable[[Any], Awaitable[None]] | None = None) -> None:
        """Fetch what `name` is delivered into `inbox` until it closes, binding again after the connection was lost.
        `create` makes a live consumer again when the server dropped it for idling past `_LIVE_IDLE_S` (the link was down that
        long); it starts at the newest message, as a live reader's first read did."""
        sub = None
        while not inbox.closed:
            try:
                sub = sub or await self._link.within(lambda js: js.pull_subscribe_bind(name, self._name))
                messages = await sub.fetch(_FETCH, timeout=_FETCH_WAIT_S)
            except TimeoutError:  # nothing arrived within the wait: ask again
                continue
            except (NatsError, OSError) as exc:
                logger.warning("consumer %s: cannot fetch, trying again: %s", name, exc)
                sub = None
                if create:  # the same config on a consumer that is still there changes nothing
                    try:
                        await self._link.within(create)
                    except (NatsError, OSError) as again:
                        logger.warning("consumer %s: cannot create it again, trying again: %s", name, again)
                # adr-exempt: retry
                await asyncio.sleep(RETRY_DELAY)
                continue
            for message in messages:
                ack = lambda message=message: self._link.spawn(message.ack())  # noqa: E731
                inbox.put(Received(message.data, ack, message.metadata.sequence.stream))

    def lag(self, consumer: str) -> Lag:
        return self._link.run(lambda js: lag(js, self._name, consumer))

    def last_sequence(self) -> int:
        async def last(js) -> int:
            return (await js.stream_info(self._name)).state.last_seq

        return self._link.run(last)

    def consumers(self) -> list[str]:
        return [str(config.durable_name) for config in self._consumers]


def events_stream_name(board: str) -> str:
    return f"starpulse-events-{board}"


def events_stream(url: str, board: str) -> JetStreamStream:
    """`board`'s events stream on the NATS server at `url`, with the consumer of every durable reader declared and each
    retired one deleted."""
    consumers = [
        consumer_config(name, [subject_of(stream) for stream in streams], ack_wait=READER_ACK_WAIT_S)
        for name, streams in DURABLE.items()
    ]
    return JetStreamStream(url, events_stream_name(board), [f"{SUBJECT_PREFIX}>"], consumers, RETIRED)
