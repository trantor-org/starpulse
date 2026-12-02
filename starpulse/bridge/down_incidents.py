"""The board-down incidents the task actor missed: a finder with StarPulse down publishes `incident.starpulse.<key>`
straight to NATS, where the stream retains it, and nothing records it on return.

`follow` reads the stream's `incident.starpulse.>` messages after its cursor (`bridge:down-incidents`, the stream sequence
of the last one it took), so a restart takes what was published while StarPulse was down, then each one as it lands. Each
is asked of the task actor as an API open is (`incident_requests`): the actor files the owner, or joins the open owner that
records the source, so an incident the finder also asked of the API while the board was up is recorded once. A first start
begins at the stream's end.
"""

import json
import logging
from typing import Any

from nats.js.api import ConsumerConfig, DeliverPolicy

from starpulse.bridge.publisher import Publisher, Unavailable
from starpulse.bridge.subjects import INCIDENT
from starpulse.event_log import incident_requests
from starpulse.event_log.event_log import EventLog
from starpulse.event_log.wake import RETRY_DELAY, StopEvent

logger = logging.getLogger(__name__)

CURSOR = "bridge:down-incidents"
SUBJECTS = f"{INCIDENT}{incident_requests.BOARD_DOWN}.>"


def _request(log: EventLog, message: Any) -> None:
    """Ask the actor to record the incident `message` carries, then move the cursor past it; a failure is logged and
    the message is not asked again, as the next one's cursor passes it."""
    try:
        body = json.loads(message.data)
        incident_requests.request(
            log, message.subject, {"type": body["type"], "key": body["key"], "finder": body["finder"]}
        )
        log.checkpoints.save(CURSOR, message.metadata.sequence.stream)
    except Exception:  # noqa: BLE001 - one unreadable message must not stop the ones after it
        logger.exception("bridge: the board-down incident %s was not requested", message.subject)


def follow(link: Publisher, stream: str, log: EventLog, stop: StopEvent) -> None:
    """Request each board-down incident published after the cursor, and each one that lands, until `stop` is set,
    waiting for a server that is down."""

    async def receive(message: Any) -> None:
        _request(log, message)

    async def subscribe(js: Any) -> Any:
        last = (await js.stream_info(stream)).state.last_seq
        saved, _ = log.checkpoints.load(CURSOR)
        after = last if saved is None else min(saved, last)  # a recreated store restarts its sequences
        if after != saved:
            log.checkpoints.save(CURSOR, after)
        config = ConsumerConfig(deliver_policy=DeliverPolicy.BY_START_SEQUENCE, opt_start_seq=after + 1)
        return await js.subscribe(SUBJECTS, stream=stream, cb=receive, ordered_consumer=True, config=config)

    try:
        while not stop.is_set():
            try:
                link.run(subscribe)
                break
            except Unavailable as exc:  # the server is down; the subscription is made once it answers
                logger.warning("bridge: cannot follow the board-down incidents, retrying: %s", exc)
                # adr-exempt: retry
                stop.wait(RETRY_DELAY)
        stop.wait()
    finally:
        link.close()
