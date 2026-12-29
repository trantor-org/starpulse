"""Follow the board's change stream: `follow` pulls a durable consumer and hands each batch of entries to a handler.

The public contract is the subject and the entry's `fields`. A subject is the logical one the bridge publishes without its
`starpulse.<board>.` prefix (`alert-notice.>`, `task.*.moved`), or one of the events stream's (`events.task:moments`);
the stream, its address and the board come from the config file, so a rename of either breaks no consumer.

`follow` owns the loop and the ack. It binds to the durable by name, so a restart resumes from the last acked entry. A
handler answers a batch with an `Outcome`: `DONE` acks it, `RETRY` (or a raised exception) naks it with a delay and
`DROP` terminates it. Delivery is at least once, so a handler is idempotent. While a handler runs, `follow` renews the
batch's ack deadline, so a long one is not delivered again.
"""

import asyncio
import contextlib
import json
import logging
import math
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal

import nats
from nats.errors import Error as NatsError
from nats.errors import TimeoutError as FetchTimeout
from nats.js.api import AckPolicy, ConsumerConfig, DeliverPolicy

from starpulse.bridge.following.durable import events_stream_name
from starpulse.event_log.outbox.stream import SUBJECT_PREFIX
from starpulse.runtime.config.loading import load

__all__ = ["Entry", "Outcome", "follow"]

logger = logging.getLogger(__name__)

# Beats per ack deadline: a missed beat or two does not let the entry be delivered again.
BEATS = 4


class Outcome(StrEnum):
    DONE = "done"  # the batch is handled: ack it
    RETRY = "retry"  # a failure a later delivery may mend: nak it with a delay
    DROP = "drop"  # a failure no redelivery mends: terminate it


@dataclass(frozen=True)
class Entry:
    """One entry of the stream: its logical subject, event id and record (`fields`)."""

    subject: str
    event_id: str
    fields: dict[str, Any]


Handler = Callable[[list[Entry]], Awaitable[Outcome]]


async def follow(
    config: Path,
    subject: str,
    durable: str,
    handler: Handler,
    stop: asyncio.Event,
    *,
    deliver: Literal["all", "new"] = "all",
    batch: int = 1,
    concurrency: int = 1,
    ack_wait_s: float = 30.0,
    max_deliver: int = 10,
    fetch_s: float = 5.0,
    retry_s: float = 15.0,
    started: Callable[[], Awaitable[object]] | None = None,
    bound: Callable[[bool, float], object] | None = None,
) -> None:
    """Hand `handler` the entries of `subject`, up to `batch` at once and `concurrency` batches in flight, until `stop` is set.

    `config` is the StarPulse config file. `deliver` is where a new `durable` starts: the whole history or only what
    follows. An entry no handler settled after `max_deliver` deliveries is dropped. `started` runs once the durable
    exists, before the first fetch, and a stop waits for the batches in flight. `bound` is told, each time the durable
    is bound, whether it has yet to deliver anything and how many seconds its stream keeps an entry.
    """
    bridge = load(config, adapters=False).bridge
    url, board = f"nats://127.0.0.1:{bridge.port}", bridge.board
    if subject.startswith(SUBJECT_PREFIX):
        stream, prefix = events_stream_name(board), ""
    else:
        stream, prefix = f"starpulse-{board}", f"starpulse.{board}."
    consumer = ConsumerConfig(
        ack_policy=AckPolicy.EXPLICIT,
        deliver_policy=DeliverPolicy.ALL if deliver == "all" else DeliverPolicy.NEW,
        ack_wait=ack_wait_s,
        max_deliver=max_deliver,
        max_ack_pending=batch * concurrency,
    )
    client: Any = None
    beat_s = ack_wait_s / BEATS

    async def bind() -> Any:
        nonlocal client, beat_s
        # nats-py restores a lost connection itself, and closes for good on an error such as a refused credential.
        if client is None or client.is_closed:
            client = await _connected(url, stop)
        if client is None:
            return None
        subscription = await client.jetstream().pull_subscribe(
            f"{prefix}{subject}", durable=durable, stream=stream, config=consumer
        )
        # a durable that exists keeps the deadline it was made with, whatever `ack_wait_s` now says: beat inside that one
        try:
            info = await subscription.consumer_info()
            if bound:
                max_age = (await client.jetstream().stream_info(stream)).config.max_age
                bound(not (info.delivered and info.delivered.consumer_seq), max_age or math.inf)
        except BaseException:
            with contextlib.suppress(NatsError, OSError):  # the failure that ends this try is the one reported
                await subscription.unsubscribe()
            raise
        beat_s = min(ack_wait_s, info.config.ack_wait or ack_wait_s) / BEATS
        return subscription

    free, handling = asyncio.Semaphore(concurrency), set()

    async def settle(received: list[Any]) -> None:
        messages, entries = [], []
        for message in received:
            try:
                entries.append(_entry(message, prefix))
            except (ValueError, KeyError, TypeError) as exc:
                logger.error("%s: entry dropped: %s: %s", durable, type(exc).__name__, exc)
                try:
                    await message.term()
                except (NatsError, OSError) as lost:  # left unacked: the server delivers it again after `ack_wait`
                    logger.warning("%s: entry not terminated: %s: %s", durable, type(lost).__name__, lost)
            else:
                messages.append(message)
        if not messages:
            free.release()
            return
        try:
            outcome = await _beating(messages, handler(entries), beat_s)
        except Exception:
            logger.exception("%s: %d entries not handled; delivered again in %ss", durable, len(messages), retry_s)
            outcome = Outcome.RETRY
        finally:
            free.release()
        try:
            for message in messages:
                if outcome is Outcome.DONE:
                    await message.ack()
                elif outcome is Outcome.DROP:
                    await message.term()
                else:
                    await message.nak(delay=retry_s)
        except (
            NatsError,
            OSError,
        ) as exc:  # the connection dropped: the server delivers the rest again after `ack_wait`
            logger.warning("%s: %s not settled: %s: %s", durable, outcome, type(exc).__name__, exc)

    async def pull(subscription: Any) -> None:
        while not stop.is_set():
            await free.acquire()
            if stop.is_set():  # the stop came while every permit was held
                free.release()
                return
            try:
                subscription = subscription or await bind()
                if subscription is None:
                    return  # `stop` came before the connection
                messages = await subscription.fetch(batch, timeout=fetch_s)
            except FetchTimeout:
                free.release()
                continue
            except (NatsError, OSError) as exc:
                free.release()
                if stop.is_set():
                    return
                logger.warning(
                    "%s: stream read failed, trying again in %ss: %s: %s", durable, retry_s, type(exc).__name__, exc
                )
                if subscription:
                    with contextlib.suppress(NatsError):
                        await subscription.unsubscribe()
                subscription = None
                await _pause(stop, retry_s)
                continue
            except BaseException:
                free.release()
                raise
            task = asyncio.create_task(settle(messages))
            handling.add(task)
            task.add_done_callback(handling.discard)

    try:
        subscription = await _retried(bind, stop, retry_s)
        if started and not stop.is_set():
            await started()
        if subscription is not None:
            await pull(subscription)
    finally:
        try:
            await asyncio.gather(*handling)
        finally:
            # Not `drain`: it waits on a queue a pull fetch never marks done, until its 30 s timeout.
            # `close` still writes the buffered acks.
            if client:
                await client.close()


def _entry(message: Any, prefix: str) -> Entry:
    body = json.loads(message.data)
    return Entry(message.subject.removeprefix(prefix), str(body["event_id"]), dict(body["fields"]))


async def _beating(messages: list[Any], work: Awaitable[Outcome], beat_s: float) -> Outcome:
    """`work`'s outcome, renewing each message's ack deadline every `beat_s` while it runs."""
    run = asyncio.ensure_future(work)
    try:
        while not (await asyncio.wait({run}, timeout=beat_s))[0]:  # adr-exempt: heartbeat
            await asyncio.gather(*(message.in_progress() for message in messages))
    finally:
        if not run.done():
            run.cancel()
    return run.result()


async def _connected(url: str, stop: asyncio.Event) -> Any:
    """A new connection to `url`; None when `stop` is set before it is made, so a stop ends a connect at once."""
    connecting = asyncio.ensure_future(nats.connect(url, max_reconnect_attempts=-1, connect_timeout=5))
    stopping = asyncio.ensure_future(stop.wait())
    try:
        await asyncio.wait({connecting, stopping}, return_when=asyncio.FIRST_COMPLETED)
    except BaseException:
        if connecting.done() and not connecting.cancelled() and connecting.exception() is None:
            await connecting.result().close()  # connected as the cancel came: no caller holds it yet
        connecting.cancel()
        raise
    finally:
        stopping.cancel()
    if connecting.done():
        return connecting.result()
    connecting.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await connecting
    return None


async def _retried(call: Callable[[], Awaitable[Any]], stop: asyncio.Event, retry_s: float) -> Any:
    """`call`'s answer, asked again every `retry_s` while the server does not give one; None once `stop` is set."""
    while not stop.is_set():
        try:
            return await call()
        except (NatsError, OSError) as exc:
            logger.warning("NATS not ready, trying again in %ss: %s: %s", retry_s, type(exc).__name__, exc)
            await _pause(stop, retry_s)
    return None


async def _pause(stop: asyncio.Event, seconds: float) -> None:
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(stop.wait(), seconds)  # adr-exempt: retry
