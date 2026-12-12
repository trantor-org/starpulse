"""The board-down incidents the task actor missed: a finder with StarPulse down publishes `incident.starpulse.<key>`
straight to NATS, where the stream retains it, and nothing records it on return.

`follow` reads the stream's `incident.starpulse.>` messages after its cursor (`bridge:down-incidents`, the stream sequence
of the last one it took), so a restart takes what was published while StarPulse was down, then each one as it lands. Each
is asked of the task actor as an API open is (`incident_requests`): the actor files the owner, or joins the open owner that
records the source, so an incident the finder also asked of the API while the board was up is recorded once. A first start
begins at the stream's end, and a cursor past the stream's last message (the stream was recreated) restarts at its first.
"""

import asyncio
import json
import logging
import re
from typing import Any

from nats.js.api import ConsumerConfig, DeliverPolicy
from sqlalchemy.exc import OperationalError

from starpulse.bridge.publisher import Publisher, Unavailable
from starpulse.bridge.subjects import INCIDENT
from starpulse.contracts.adapters import REF_PATTERN
from starpulse.event_log import incident_requests
from starpulse.event_log.event_log import EventLog
from starpulse.event_log.wake import RETRY_DELAY, StopEvent

logger = logging.getLogger(__name__)

CURSOR = "bridge:down-incidents"
SUBJECTS = f"{INCIDENT}{incident_requests.BOARD_DOWN}.>"


def _request(log: EventLog, message: Any) -> None:
    """Ask the actor to record the incident `message` carries, then move the cursor past it. An unreadable message is
    logged and passed; a busy store raises, for the caller to ask again before any message after it. One at or before
    the cursor is a replay (an ordered consumer reset before it delivered anything restarts at sequence 1) and is
    dropped."""
    sequence = message.metadata.sequence.stream
    if sequence <= (log.checkpoints.load(CURSOR)[0] or 0):
        return
    try:
        body = json.loads(message.data)
        row = {"type": body["type"], "key": body["key"], "finder": body["finder"]}
        cites = body.get("cites")  # a publisher's body is checked as the API checks a request
        if isinstance(cites, list) and (refs := [ref for ref in cites if re.fullmatch(REF_PATTERN, str(ref))]):
            row["cites"] = refs
    except ValueError, KeyError, TypeError:
        logger.exception("bridge: the board-down incident %s is unreadable", message.subject)
    else:
        incident_requests.request(log, message.subject, row)
    log.checkpoints.save(CURSOR, sequence)


def follow(link: Publisher, stream: str, log: EventLog, stop: StopEvent) -> None:
    """Request each board-down incident published after the cursor, and each one that lands, until `stop` is set,
    waiting for a server that is down."""

    async def receive(message: Any) -> None:
        while not stop.is_set():
            try:
                _request(log, message)
            except OperationalError as exc:  # the next message waits behind this one, so the cursor never skips it
                logger.warning(
                    "bridge: the board-down incident %s was not requested, retrying: %s", message.subject, exc
                )
                await asyncio.sleep(RETRY_DELAY)  # adr-exempt: retry
            except Exception:  # noqa: BLE001 - one failing message must not stop the ones after it
                logger.exception("bridge: the board-down incident %s was not requested", message.subject)
                return
            else:
                return

    async def subscribe(js: Any) -> Any:
        last = (await js.stream_info(stream)).state.last_seq
        saved, _ = log.checkpoints.load(CURSOR)
        after = last if saved is None else saved if saved <= last else 0  # a recreated stream restarts its sequences
        if after != saved:
            log.checkpoints.save(CURSOR, after)
        config = ConsumerConfig(deliver_policy=DeliverPolicy.BY_START_SEQUENCE, opt_start_seq=after + 1)
        return await js.subscribe(SUBJECTS, stream=stream, cb=receive, ordered_consumer=True, config=config)

    try:
        while not stop.is_set():
            try:
                link.run(subscribe)
                break
            except (Unavailable, OperationalError) as exc:  # the server or the store is down; try again
                logger.warning("bridge: cannot follow the board-down incidents, retrying: %s", exc)
                # adr-exempt: retry
                stop.wait(RETRY_DELAY)
        stop.wait()
    finally:
        link.close()
