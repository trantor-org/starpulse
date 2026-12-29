"""The messages waiting for a session, for one that asks for them (`POST /api/v1/sessions/{id}:collect`).

They wait on the session's own consumer of the events stream, the one the bridge delivers from (`bridge.following.delivery`), so a
session collects what no route pushed to it, in the words the push would have used."""

import json
import logging
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from starpulse.bridge.following.consumers import Consumers
from starpulse.bridge.following.delivery import Event, JetStreamMailbox
from starpulse.bridge.publishing.publisher import Publisher
from starpulse.bridge.subjects.naming import stream_subjects
from starpulse.event_log.outbox.stream import Unavailable
from starpulse.event_log.tasks.incident_scope import token
from starpulse.runtime.sessions.delivery import held_back, line_for, passes_over
from starpulse.views.ports.services import Collected

logger = logging.getLogger(__name__)


def _message(event: Event) -> dict[str, Any]:
    try:
        body = json.loads(event.body)
    except ValueError:
        body = None
    if not isinstance(body, dict):
        body = {}
    # an incident comes straight from its finder: its body names no event id, and one is published once per subject
    at = body.get("at")
    sent = at if isinstance(at, (int, float)) else time.time()
    return {
        "id": str(body.get("event_id") or f"{event.subject}@{sent}"),
        "text": line_for(event).text,
        "sentOn": datetime.fromtimestamp(sent, UTC),
    }


def collector(config: Any, frozen: Callable[[str], bool]) -> Callable[[str], Collected]:
    """The collector over the `[bridge]` server's events stream: up to 100 messages a call, none for a session no
    subscription made a consumer for. It raises `Unavailable` when the server does not answer. Messages never marked
    delivered wait for the next call, once the server's ack wait has passed, and so does feedback on a task that is
    `frozen`."""
    stream = f"starpulse-{config.bridge.board}"
    link = Publisher(f"nats://127.0.0.1:{config.bridge.port}", stream, stream_subjects(config.bridge.board))
    mailbox, consumers = JetStreamMailbox(link, stream), Consumers(link, stream)

    def collect(session: str) -> Collected:
        name = token(session)
        if not consumers.get(name).filters:
            return Collected([], lambda: None)
        fetched = mailbox.fetch(name, lambda event: held_back(event, frozen))
        marked = False

        def delivered() -> None:
            nonlocal marked
            if marked:  # a repeated answer marks them again, and the server refuses a second ack
                return
            try:
                fetched.ack()
                marked = True
            except Unavailable as exc:
                logger.warning("the messages session %s collected will be sent again: %s", session, exc)

        return Collected([_message(event) for event in fetched.events if not passes_over(event)], delivered)

    return collect
