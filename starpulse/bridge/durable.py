"""The one place a StarPulse JetStream consumer, and a stream that keeps a message only while one wants it, is configured.

A consumer acknowledges each message explicitly, after its own write commits, so a crash redelivers rather than loses.
The stream keeps a message until every consumer filtering its subject acked it (interest retention): a message no
consumer filters is dropped on publish, so a consumer is created before the first publish. `MaxAge` is the backstop for
a consumer that never acks. `lag` is what a consumer has not yet acked.
"""

import time
from collections.abc import Mapping, Sequence
from contextlib import suppress

from nats.errors import MaxPayloadError
from nats.js.api import AckPolicy, ConsumerConfig, DeliverPolicy, RetentionPolicy, StorageType, StreamConfig
from nats.js.errors import NotFoundError

from starpulse.bridge.publisher import Publisher
from starpulse.event_log.stream import Lag, Rejected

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
) -> ConsumerConfig:
    """A durable consumer of `filters` that acks each message explicitly; an empty filter would mean every subject."""
    return ConsumerConfig(
        durable_name=name,
        filter_subjects=list(filters),
        deliver_policy=deliver_policy,
        ack_policy=AckPolicy.EXPLICIT,
        metadata=dict(metadata) if metadata else None,
    )


async def lag(js, stream: str, name: str) -> Lag:  # noqa: ANN001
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
    return Lag(pending, time.time() - oldest)


async def _nothing(_js) -> None:  # noqa: ANN001
    """The stream is declared, with its consumers, before any operation: this one only asks for that."""


async def _delete(js, stream: str, names: Sequence[str]) -> None:  # noqa: ANN001
    for name in names:
        with suppress(NotFoundError):
            await js.delete_consumer(stream, name)


class JetStreamStream:
    """The `Stream` port over a JetStream stream of `stream_config`, with `consumers` created before the first publish."""

    def __init__(self, url: str, name: str, subjects: Sequence[str], consumers: Sequence[ConsumerConfig] = ()) -> None:
        self._name, self._consumers = name, list(consumers)
        self._link = Publisher(
            url, name, list(subjects), config=stream_config(name, subjects), consumers=self._consumers
        )

    def publish(self, subject: str, body: bytes, msg_id: str) -> None:
        try:
            self._link.publish(subject, body, msg_id)
        except MaxPayloadError as exc:
            raise Rejected(str(exc)) from exc

    def add(self, configs: Sequence[ConsumerConfig]) -> None:
        """Create `configs` now and again whenever the stream is declared; raises `Unavailable` when the server does not answer."""
        names = [config.durable_name for config in configs]
        self._consumers[:] = [c for c in self._consumers if c.durable_name not in names] + list(configs)
        self._link.run(_nothing)

    def remove(self, names: Sequence[str]) -> None:
        self._link.run(lambda js: _delete(js, self._name, names))
        self._consumers[:] = [config for config in self._consumers if config.durable_name not in names]

    def lag(self, consumer: str) -> Lag:
        return self._link.run(lambda js: lag(js, self._name, consumer))

    def consumers(self) -> list[str]:
        return [str(config.durable_name) for config in self._consumers]
