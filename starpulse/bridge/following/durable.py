"""The one place a StarPulse JetStream consumer, and a stream that keeps a message only while one wants it, is configured.

A consumer acknowledges each message explicitly, after its own write commits, so a crash redelivers rather than loses.
The stream keeps a message until every consumer filtering its subject acked it (interest retention): a message no
consumer filters is dropped on publish, so a consumer is created before the first publish. `MaxAge` is the backstop for
a consumer that never acks. `lag` is what a consumer has not yet acked, aged from no earlier than the consumer's creation.
"""

import asyncio
import contextlib
import json
import logging
import queue
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import replace
from typing import Any, TypeVar

from nats.errors import Error as NatsError
from nats.errors import MaxPayloadError
from nats.js.api import AckPolicy, ConsumerConfig, DeliverPolicy, Header, RetentionPolicy, StorageType, StreamConfig
from nats.js.errors import NotFoundError

from starpulse.bridge.publishing.publisher import Publisher, delete_consumers
from starpulse.event_log.outbox.stream import SUBJECT_PREFIX, Inbox, Lag, Received, Rejected, subject_of
from starpulse.event_log.readers.readers import DURABLE, RETIRED
from starpulse.event_log.tasks.incident_scope import token
from starpulse.event_log.wakes.wake import RETRY_DELAY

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
    for subject in info.config.filter_subjects or [info.config.filter_subject or ">"]:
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
#: The share of that wait after which a request is asked again, so one is always open while the last runs out.
_ASK_AGAIN = 0.8
#: The statuses of a request that ended with no message for it: nothing was waiting (404), or its time ran out (408).
_EXPIRED = ("404", "408")
#: What the server answers the last message of a request with, when it takes no more.
_COMPLETED = "Batch Completed"
_NEXT = "$JS.API.CONSUMER.MSG.NEXT"
#: Resets a consumer to its ack floor, so what was delivered and never acked is delivered again now, in stream order.
_RESET = "$JS.API.CONSUMER.RESET"
_RESET_WAIT_S = 5.0
#: How long a live reader's consumer survives with no fetch, in seconds, when its reader died without deleting it.
_LIVE_IDLE_S = 120.0
#: How long closing a live reader waits for its consumer's delete. A process closes its readers one after another, and a
#: killed `serve` takes the server with it, so a longer wait on each keeps the worker alive as an orphan.
_DELETE_WAIT_S = 1.0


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

    def signal(self, topic: str) -> None:
        self._link.signal(self._core(topic), wait=False)

    def listen(self, topic: str, callback: Callable[[], None]) -> None:
        self._link.listen(self._core(topic), callback)
        self._link.run(self._link.attach)  # connects now, and subscribes on a connection already open

    def _core(self, topic: str) -> str:
        """The core subject of `topic`: under the stream's name, which no stream subject (`events.>`) covers."""
        return f"{self._name}.{token(topic)}"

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
        """The inbox of a pump that fetches `consumer`'s messages: the durable consumer declared with the stream, from the
        oldest it has not acked, or a consumer of its own that starts at the newest message once this returns, and is
        deleted with the inbox."""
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
                try:  # not `run`: its deadline is longer, and giving up there drops the shared connection
                    self._link.spawn(self._link.within(delete)).result(_DELETE_WAIT_S)
                except NatsError, OSError, TimeoutError:
                    logger.warning("consumer %s: not deleted, the server drops it when idle", name)

        inbox = _Inbox(release)
        pump = self._link.spawn(self._pump(inbox, name, create if live else None, reset=not live))
        return inbox

    async def _reset(self, name: str) -> None:
        """Give up what the consumer `name` delivered to a reader before this one: it would otherwise come again only after
        its ack wait, behind newer messages."""
        client = await self._link.client()
        reply = await client.request(f"{_RESET}.{self._name}.{name}", timeout=_RESET_WAIT_S)
        if error := json.loads(reply.data).get("error"):
            raise NatsError(error.get("description"))

    async def _pump(
        self, inbox: _Inbox, name: str, create: Callable[[Any], Awaitable[None]] | None = None, *, reset: bool = False
    ) -> None:
        """Deliver what the consumer `name` holds into `inbox` until it closes, by one pull request at a time for up to
        `_FETCH` messages, asked again before it runs out or expires and once the connection is lost, binding again after
        an error. `create` makes a live consumer again when the server dropped it for idling past `_LIVE_IDLE_S` (the link was down that
        long); it starts at the newest message, as a live reader's first read did. `reset` resets the consumer once,
        before the first request."""
        due = self._link.renewals()
        try:
            while not inbox.closed:
                try:
                    if reset:
                        await self._reset(name)
                        reset = False
                    await self._request_until_refused(inbox, name, due)
                except (NatsError, OSError) as exc:
                    logger.warning("consumer %s: cannot fetch, trying again: %s", name, exc)
                    if create:  # the same config on a consumer that is still there changes nothing
                        try:
                            await self._link.within(create)
                        except (NatsError, OSError) as again:
                            logger.warning("consumer %s: cannot create it again, trying again: %s", name, again)
                    # adr-exempt: retry
                    await asyncio.sleep(RETRY_DELAY)
        finally:
            self._link.unrenewed(due)

    async def _request_until_refused(self, inbox: _Inbox, name: str, due: asyncio.Event) -> None:
        """Ask for messages, as many times as each batch runs short, until the server refuses a request or the link fails."""
        client = await self._link.client()
        taken = 0
        refused: list[str] = []

        async def deliver(message: Any) -> None:
            nonlocal taken
            if status := (message.headers or {}).get(Header.STATUS.value):
                note = message.headers.get(Header.DESCRIPTION.value, "")
                if note == _COMPLETED:
                    due.set()
                elif status not in _EXPIRED:  # an expired request is asked again below
                    refused.append(f"{status} {note}")
                    due.set()
                return
            inbox.put(Received(message.data, self._link.acknowledger(message), message.metadata.sequence.stream))
            taken += 1
            if taken >= _FETCH // 2:
                due.set()

        reply = client.new_inbox()
        sub = await client.subscribe(reply, cb=deliver)
        try:
            while not inbox.closed:
                due.clear()
                taken = 0
                request = json.dumps({"batch": _FETCH, "expires": int(_FETCH_WAIT_S * 1e9)}).encode()
                await client.publish(f"{_NEXT}.{self._name}.{name}", request, reply=reply)
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(due.wait(), _FETCH_WAIT_S * _ASK_AGAIN)
                if refused:
                    raise NatsError(refused[0])
        finally:
            with contextlib.suppress(NatsError, OSError):
                await sub.unsubscribe()

    def lag(self, consumer: str) -> Lag:
        return self._link.run(lambda js: lag(js, self._name, consumer))

    def consumers(self) -> list[str]:
        return [str(config.durable_name) for config in self._consumers]


def events_stream_name(board: str) -> str:
    return f"starpulse-events-{board}"


def _reader_consumers() -> list[ConsumerConfig]:
    return [
        consumer_config(name, [subject_of(stream) for stream in streams], ack_wait=READER_ACK_WAIT_S)
        for name, streams in DURABLE.items()
    ]


def relay_declaration(url: str, board: str) -> dict[str, Any]:
    """What the store's writer publishes `board`'s events with: the server, and the JetStream API requests that declare
    the stream and every durable reader's consumer. The stream drops a message no consumer wants, so it declares them
    all before its first publish, not only once a reader connects."""
    name = events_stream_name(board)
    declare = [(f"$JS.API.STREAM.CREATE.{name}", stream_config(name, [f"{SUBJECT_PREFIX}>"]).as_dict())]
    declare += [
        (
            f"$JS.API.CONSUMER.DURABLE.CREATE.{name}.{consumer.durable_name}",
            {"stream_name": name, "config": consumer.as_dict()},
        )
        for consumer in _reader_consumers()
    ]
    return {"url": url, "declare": declare}


def events_stream(url: str, board: str) -> JetStreamStream:
    """`board`'s events stream on the NATS server at `url`, with the consumer of every durable reader declared and each
    retired one deleted."""
    return JetStreamStream(url, events_stream_name(board), [f"{SUBJECT_PREFIX}>"], _reader_consumers(), RETIRED)
