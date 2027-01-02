"""The bridge context: a thread of the `contexts` child that publishes the event log to the supervised NATS server and
keeps each session's consumer on the subjects of the task it holds, applying `subscribe` and `unsubscribe` too, and
answers for its consumers' lag (`bridge.following.requests`); what it counts, the messages it published and those a consumer gave
up on (the server's max-deliveries advisory, subscribed beside the requests), is counted with prometheus_client, which the
`contexts` child serves.

It reads the events stream as the durable reader `bridge`, which acks once per batch: a crash replays at most one batch,
which the stream's message ids and the idempotent subscriber absorb. A first start begins at the first message the stream
holds. A down server only delays an entry: the publish is retried until it lands.
"""

import logging
import threading
from collections.abc import Callable, Collection, Mapping
from typing import Any

from nats.errors import MaxPayloadError
from nats.js.errors import BadRequestError
from pydantic import ValidationError

from starpulse.bridge.following import down_incidents, ingest
from starpulse.bridge.following.consumers import Consumers
from starpulse.bridge.following.delivery import Delivery, JetStreamMailbox, Route
from starpulse.bridge.following.durable import events_stream, events_stream_name
from starpulse.bridge.following.requests import serve
from starpulse.bridge.following.subscriber import DISPATCHED, ENDED, Settle, Subscriber
from starpulse.bridge.publishing.metrics import ConsumerLag, GivenUp, Published, given_up_subject
from starpulse.bridge.publishing.publisher import Publisher, Unavailable
from starpulse.bridge.subjects.naming import (
    STREAMS,
    headers_for,
    payload,
    stream_subjects,
    subject_for,
    wake_subject,
)
from starpulse.bridge.subjects.subscriptions import Rules
from starpulse.event_log.log.event_log import Entry, EventLog
from starpulse.event_log.readers import readers
from starpulse.event_log.sessions import switched
from starpulse.event_log.state.bucket import Bucket
from starpulse.event_log.wakes.wake import RETRY_DELAY, StopEvent

__all__ = ["run"]

logger = logging.getLogger(__name__)


def _reconcile(subscriber: Subscriber, stop: StopEvent) -> None:
    while not stop.is_set():
        try:
            return subscriber.reconcile()
        except Unavailable as exc:  # the server is down; the subscriptions are reconciled before the tail starts
            logger.warning("bridge: cannot reconcile the sessions' subscriptions, retrying: %s", exc)
            # adr-exempt: retry
            stop.wait(RETRY_DELAY)


def run(
    log: EventLog,
    publisher: Publisher,
    board: str,
    subscriber: Subscriber,
    stop: StopEvent,
    woke: Callable[[], None] = lambda: None,
    published: Published | None = None,
    heard: Callable[[float], None] = lambda _at: None,
) -> None:
    """Publish and subscribe until `stop` is set; `woke` runs after each entry, when a session's consumer may have news, and
    `heard` as each arrives, with its time."""

    published = published or Published()

    def handle(entry: Entry) -> None:
        heard(entry.at)
        subject = subject_for(board, entry, subscriber.uuid_of)
        # an event no session asks for is left out of the stream: each publish costs the bridge a round trip, and each one
        # waiting on a wildcard consumer a delivery pass
        asked = subject is None or subscriber.asks(subject)
        try:
            subscriber.expects(entry)
        except BadRequestError as exc:  # as below: refused for good, and the publish still lands in the stream
            logger.error("bridge: entry %s subscription is refused and skipped: %s", entry.id, exc)
        if subject and asked:
            try:
                publisher.publish(subject, payload(entry), entry.event_id, headers_for(board, subject, entry))
            except MaxPayloadError:  # no retry can land it; the entry stays in the event log
                logger.error(
                    "bridge: entry %s for %s exceeds the server's payload limit and is not published", entry.id, subject
                )
            except (
                ValidationError
            ) as refused:  # no model defines its shape, so no subscriber may read it; it stays in the log
                logger.error(
                    "bridge: entry %s for %s breaks its message model and is not published: %s",
                    entry.id,
                    subject,
                    refused,
                )
            else:
                published.count(subject)
        try:
            subscriber.handle(entry)
        except BadRequestError as exc:  # the server refuses this subscription for good; retrying only stalls the tail
            logger.error("bridge: entry %s subscription is refused and skipped: %s", entry.id, exc)
        grants = entry.fields.get("event") in (DISPATCHED, ENDED)  # a dispatch's new consumer replays what it holds
        if asked or grants:
            woke()

    try:
        _reconcile(subscriber, stop)
        log.read(readers.BRIDGE, STREAMS).run(handle, stop, transient=(Unavailable,))
    finally:
        publisher.close()


def _deliver(delivery: Delivery, link: Publisher, stop: StopEvent, registered: Callable[[], None]) -> None:
    try:
        registered()
        delivery.run(stop)
    finally:
        link.close()


def start(
    port: int,
    board: str,
    rules: Mapping[str, Rules],
    log: EventLog,
    feed: Callable[[], Any],
    stop: StopEvent,
    route: Route | None = None,
    settle: Settle | None = None,
    registered: Callable[..., None] = lambda _at=None: None,
    events: ingest.Request | None = None,
    running: Callable[[str], bool] | None = None,
    held: Callable[[str], bool] | None = None,
    bound: Callable[[str], str | None] | None = None,
    *,
    state: Bucket,
    halted: Callable[[Collection[str]], Collection[str]] = lambda _names: (),
    busy: Callable[[str], bool] = lambda _name: False,
    background: Callable[[Callable[[], None]], Callable[[], None]] = lambda work: work,
) -> Callable[[], None]:
    """Start the bridge over `log` for `board`, ending when `stop` is set; `feed()` is the board's read side. Return its reload.
    The board-down incidents it takes are asked of the task actor through `state` (`incident_requests`).

    `route` finds how to reach a session's consumer: with it, the events waiting on a consumer it knows are delivered
    (`bridge.following.delivery`); `running` says whether a consumer's session runs, so a routeless one that does leaves delivery behind while `held` says an open task names it as holder; `halted` picks the sessions that hold a frozen task, whose events all wait, and `busy` says whether one takes nothing now, asked for each consumer apart as it asks the session's machine; `bound` is the task it was bound to, whose finish costs an ended session its explicit subscriptions. `settle` runs after each lane move and `reconcile`, where `background` runs it (`Subscriber`). `registered` runs when the delivery starts and each time a session registers, and with its time for each event the bridge handles: it must not hold its caller up. `events` applies what producers publish to the
    board's ingest (`bridge.following.ingest`); without it none is applied.
    """
    stream = f"starpulse-{board}"
    url = f"nats://127.0.0.1:{port}"
    publisher = Publisher(url, stream, stream_subjects(board))
    subscriber = Subscriber(
        board,
        rules,
        Consumers(publisher, stream),
        feed,
        settle,
        running,
        bound,
        lambda session: switched.of(state, session) is not None,
        background,
    )
    delivery: Delivery | None = None
    mailbox: JetStreamMailbox | None = None
    if route:
        link = Publisher(url, stream, stream_subjects(board))
        mailbox = JetStreamMailbox(link, stream)
        delivery = Delivery(
            mailbox,
            route,
            **({"running": running} if running else {}),
            **({"held": held} if held else {}),
            halted=halted,
            busy=busy,
        )
        link.listen(
            wake_subject(board), lambda: (registered(), delivery.wake())
        )  # `board_subscribe` signals it once a session's route is registered
        threading.Thread(
            target=_deliver, args=(delivery, link, stop, registered), name="bridge-delivery", daemon=True
        ).start()
    wake = delivery.wake if delivery else lambda: None
    published = Published()
    events_name = events_stream_name(board)
    events_log = log.stream or events_stream(url, board)
    lagged = [(events_name, events_log, events_log.consumers)]
    if delivery and mailbox:
        lagged.append((stream, mailbox, delivery.stuck))
    consumer_lag = ConsumerLag(*lagged)
    given_up = GivenUp()
    threading.Thread(
        target=run,
        args=(log, publisher, board, subscriber, stop, wake, published, registered),
        name="bridge",
        daemon=True,
    ).start()
    threading.Thread(
        target=serve,
        args=(
            url,
            board,
            subscriber,
            stop,
            consumer_lag.exposition,
            {given_up_subject(name): given_up.count for name in (stream, events_name)},
        ),
        name="bridge-requests",
        daemon=True,
    ).start()
    threading.Thread(
        target=down_incidents.follow,
        args=(Publisher(url, stream, stream_subjects(board)), stream, state, stop),
        name="bridge-down-incidents",
        daemon=True,
    ).start()
    if events:
        threading.Thread(
            target=ingest.apply, args=(url, board, events, stop), name="bridge-ingest", daemon=True
        ).start()
    return lambda: logger.info("reload: the bridge reads [bridge] at start; restart serve to apply a change")
