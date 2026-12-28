"""The board-down incidents the task actor missed: a finder with StarPulse down publishes `incident.global.<key>`
straight to NATS, where the stream retains it, and nothing records it on return.

`follow` reads the stream's `incident.global.>` messages through the durable consumer `bridge-global-incidents`, so a
restart takes what was published while StarPulse was down, then each one as it lands. Each is asked of the task actor as
an API open is (`incident_requests`): the actor files the owner, or joins the open owner that records the source, so an
incident the finder also asked of the API while the board was up is recorded once. A first start reads the last
`LOOKBACK_S` of the stream.
"""

import asyncio
import json
import logging
import re
from datetime import UTC, datetime, timedelta
from typing import Any

from nats.js.api import ConsumerConfig, DeliverPolicy

from starpulse.bridge.following.durable import JetStreamStream, lag
from starpulse.bridge.publishing.publisher import Publisher, Unavailable
from starpulse.bridge.subjects.naming import GLOBAL_INCIDENTS
from starpulse.contracts.events.adapter_records import REF_PATTERN
from starpulse.event_log.asks import incident_requests
from starpulse.event_log.log.event_log import EventLog
from starpulse.event_log.outbox.stream import Lag
from starpulse.event_log.state.bucket import Bucket
from starpulse.event_log.wakes.wake import RETRY_DELAY, StopEvent

logger = logging.getLogger(__name__)

#: Named for its filter: a durable consumer keeps the filter it was made with, so the one made for the
#: `incident.starpulse.>` subject before topics is retired (`readers.RETIRED`) rather than reused.
CONSUMER = "bridge-global-incidents"
SUBJECTS = GLOBAL_INCIDENTS
#: How far back a consumer made for the first time reads, in seconds: the bridge that makes it was itself down while
#: restarting, and a board-down incident is published exactly then.
LOOKBACK_S = 600.0


def _request(state: Bucket, message: Any) -> None:
    """Ask the actor to record the incident `message` carries. An unreadable message is logged and passed; a bucket that
    does not answer raises, for the caller to ask again before any message after it."""
    try:
        body = json.loads(message.data)
        row = {"type": body["type"], "key": body["key"], "finder": body["finder"]}
        if isinstance(failure := body.get("failure"), str) and failure.strip():
            row["failure"] = failure
        cites = body.get("cites")  # a publisher's body is checked as the API checks a request
        if isinstance(cites, list) and (refs := [ref for ref in cites if re.fullmatch(REF_PATTERN, str(ref))]):
            row["cites"] = refs
    except ValueError, KeyError, TypeError:
        logger.exception("bridge: the board-down incident %s is unreadable", message.subject)
    else:
        incident_requests.request(state, message.subject, row)


def lag_of(log: EventLog, board: str) -> Lag:
    """What `board`'s consumer has not acked, read over the events stream's connection; nothing without a stream."""
    if not isinstance(log.stream, JetStreamStream):
        return Lag(0, 0.0)
    return log.stream.run(lambda js: lag(js, f"starpulse-{board}", CONSUMER))


def follow(link: Publisher, stream: str, state: Bucket, stop: StopEvent) -> None:
    """Request each board-down incident the durable consumer was not given an ack for, and each one that lands, until
    `stop` is set, waiting for a server that is down."""

    async def receive(message: Any) -> None:
        while not stop.is_set():
            try:
                _request(state, message)
            except Unavailable as exc:  # the next message waits behind this one, so none passes it
                logger.warning(
                    "bridge: the board-down incident %s was not requested, retrying: %s", message.subject, exc
                )
                await asyncio.sleep(RETRY_DELAY)  # adr-exempt: retry
                continue
            except Exception:  # noqa: BLE001 - one failing message must not stop the ones after it
                logger.exception("bridge: the board-down incident %s was not requested", message.subject)
            await message.ack()
            return

    async def subscribe(js: Any) -> Any:
        config = ConsumerConfig(  # used only to create the consumer: one already there keeps its place
            deliver_policy=DeliverPolicy.BY_START_TIME,
            opt_start_time=datetime.now(UTC) - timedelta(seconds=LOOKBACK_S),
            max_ack_pending=1,
        )
        return await js.subscribe(SUBJECTS, stream=stream, durable=CONSUMER, cb=receive, manual_ack=True, config=config)

    try:
        while not stop.is_set():
            try:
                link.run(subscribe)
                break
            except Unavailable as exc:  # the server is down, or the last process still holds the consumer; try again
                logger.warning("bridge: cannot follow the board-down incidents, retrying: %s", exc)
                # adr-exempt: retry
                stop.wait(RETRY_DELAY)
        stop.wait()
    finally:
        link.close()
