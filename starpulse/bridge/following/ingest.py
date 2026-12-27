"""The JetStream ingest: a producer publishes a CloudEvent to `ingest.<board>.<source>.<type>.<task>` and the server applies it.

On that subject the NATS server filters what a consumer reads before Python sees it: the server's consumer reads only
its producers' sources. The stream still takes the old `ingest.<board>`: a message there is logged with its source and type, counted
(`starpulse_ingest_old_subject_total{source}`) and acknowledged without applying, so a producer still on it shows.

A message is the ingest's request as it is: the CloudEvent as the body, `Authorization: Bearer <token>` and
`Content-Type` as headers. `apply` hands each to `CloudEventsIngest`, so the token check, the producer's machines and
actors and the append are its own. The stream keeps a message until `apply` settles it, or for `MAX_AGE_S` when no
consumer filters its subject: an
accepted event is acknowledged, a refused one is logged with its type, machine and subject and dropped (no producer is waiting to be told), and one the
event log did not take is delivered again. One message is in flight at a time and the backlog waits in the stream: a
message queued in the client behind a slow apply would pass its ack wait and be delivered, and applied, again. A message the log never takes therefore holds back those behind it.
"""

import asyncio
import json
import logging
from collections.abc import Callable, Collection
from contextlib import suppress
from typing import Any

from nats.errors import MaxPayloadError
from nats.js.api import ConsumerConfig, RetentionPolicy, StorageType, StreamConfig
from nats.js.errors import NotFoundError
from prometheus_client import Counter

from starpulse.bridge.following.durable import MAX_AGE_S
from starpulse.bridge.publishing.publisher import Publisher, Unavailable
from starpulse.event_log import series
from starpulse.event_log.incident_scope import token
from starpulse.event_log.wake import RETRY_DELAY, StopEvent

__all__ = ["Producer"]

logger = logging.getLogger(__name__)

CONTENT_TYPE = "application/cloudevents+json"
DURABLE = "ingest"
Request = Callable[[str | None, str | None, bytes], tuple[int, dict[str, Any]]]
METRICS = series.registry("ingest")
_old = Counter(
    "starpulse_ingest_old_subject",
    "Messages refused from the old ingest.<board> subject, by the source they name",
    ["source"],
    registry=METRICS,
)


def stream(board: str) -> str:
    return f"starpulse-{board}-ingest"


def subject(board: str) -> str:
    return f"ingest.{board}"


def event_subject(board: str, event: dict[str, Any]) -> str:
    """`event`'s subject: its source, type and task (its `subject`, else `data.task`, else `_`), each one subject token."""
    data = event.get("data")
    task = event.get("subject") or (data.get("task") if isinstance(data, dict) else "")
    return ".".join([subject(board), *(token(part) or "_" for part in (event["source"], event["type"], task or ""))])


def filters(board: str, sources: Collection[str]) -> list[str]:
    """The server consumer's filter subjects: `ingest.<board>` and each of `sources`' own, or every source's."""
    return [subject(board), *([f"ingest.{board}.{token(s)}.>" for s in sources] or [f"ingest.{board}.>"])]


def stream_config(board: str) -> StreamConfig:
    return StreamConfig(
        name=stream(board),
        subjects=[subject(board), f"ingest.{board}.>"],
        retention=RetentionPolicy.WORK_QUEUE,
        storage=StorageType.FILE,
        max_age=MAX_AGE_S,
    )


class Producer:
    """Publishes CloudEvents to `board`'s ingest as the producer holding `token`; the connection opens on the first post."""

    def __init__(self, url: str, board: str, token: str) -> None:
        self._board, self._headers = board, {"Authorization": f"Bearer {token}", "Content-Type": CONTENT_TYPE}
        self._link = Publisher(url, stream(board), [], config=stream_config(board))

    def post(self, event: dict[str, Any]) -> int:
        """201 once the stream holds `event`, 413 when it is over the server's payload limit, 0 when the server is unreachable.

        A republish of one `source/id` is a no-op. Whether the server then applies the event is its own to settle."""
        try:
            self._link.publish(
                event_subject(self._board, event),
                json.dumps(event).encode(),
                f"{event['source']}/{event['id']}",
                self._headers,
            )
        except MaxPayloadError:
            return 413
        except Unavailable:
            return 0
        return 201

    def close(self) -> None:
        self._link.close()


def _event(raw: bytes) -> dict[str, Any]:
    try:
        event = json.loads(raw)
    except ValueError:
        return {}
    return event if isinstance(event, dict) else {}


def _named(raw: bytes) -> str:
    if not (event := _event(raw)):
        return ""
    named = " ".join(f"{key}={event[key]!r}" for key in ("type", "machine", "subject") if key in event)
    return f" [{named}]"


def apply(url: str, board: str, ingest: Request, stop: StopEvent, sources: Collection[str] = ()) -> None:
    """Apply what `sources` (every producer when empty) publish to `board`'s ingest through `ingest` until `stop` is set,
    waiting for a server that is down."""
    link, wanted = Publisher(url, stream(board), [], config=stream_config(board)), filters(board, sources)

    async def receive(message: Any) -> None:
        if message.subject == wanted[0]:
            source = str(_event(message.data).get("source", ""))
            _old.labels(source).inc()
            logger.warning(
                "ingest: refused a message on the old %s subject from %r%s", wanted[0], source, _named(message.data)
            )
            return await message.ack()
        headers = message.headers or {}
        try:
            status, body = await asyncio.get_running_loop().run_in_executor(
                None, ingest, headers.get("Authorization"), headers.get("Content-Type"), message.data
            )
        except Exception:  # the log's database is unreachable or locked; the delivery comes again
            logger.exception("ingest: applying a message failed, it is delivered again")
            return await message.nak(delay=RETRY_DELAY)
        if status == 503:
            logger.warning("ingest: the log did not take a message, it is delivered again: %s", body.get("error", ""))
            return await message.nak(delay=RETRY_DELAY)
        if status != 201:
            reason = json.dumps(body) if "detail" in body else body.get("error", "")
            logger.warning(
                "ingest: dropped a message the server refused (%s): %s%s", status, reason, _named(message.data)
            )
        await message.ack()

    async def subscribe(js: Any) -> Any:
        # `subscribe` keeps an existing consumer's config, and an update still redelivers all it holds unacknowledged, so
        # one with another limit or other filters is deleted: the work-queue stream keeps those messages for its successor
        with suppress(NotFoundError):
            held = (await js.consumer_info(stream(board), DURABLE)).config
            if held.max_ack_pending != 1 or (held.filter_subjects or [held.filter_subject]) != wanted:
                await js.delete_consumer(stream(board), DURABLE)
        return await js.subscribe(
            wanted[0],
            durable=DURABLE,
            stream=stream(board),
            cb=receive,
            manual_ack=True,
            config=ConsumerConfig(max_ack_pending=1, filter_subjects=wanted),
        )

    try:
        while not stop.is_set():
            try:
                link.run(subscribe)
                break
            except Unavailable as exc:  # the server is down; the subscription is made once it answers
                logger.warning("ingest: cannot subscribe, retrying: %s", exc)
                # adr-exempt: retry
                stop.wait(RETRY_DELAY)
        stop.wait()
    finally:
        link.close()
