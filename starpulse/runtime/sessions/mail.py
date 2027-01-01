"""The messages waiting for a session: for one that asks for them (`POST /api/v1/sessions/{id}:collect`), and for one
told in the answers to its own hooks, as a Cursor session is while its turn runs.

They wait on the session's own consumer of the events stream, the one the bridge delivers from (`bridge.following.delivery`), so a
session collects what no route pushed to it, in the words the push would have used."""

import json
import logging
import time
from collections.abc import Callable
from datetime import UTC, datetime
from functools import partial
from typing import TYPE_CHECKING, Any

from starpulse.bridge.following.consumers import Consumers, subscription_of
from starpulse.bridge.following.delivery import Event, JetStreamMailbox
from starpulse.bridge.publishing.publisher import Publisher
from starpulse.bridge.subjects.naming import stream_subjects
from starpulse.contracts.tasks.operator_ask import automated
from starpulse.event_log.asks import prompted
from starpulse.event_log.outbox.stream import Unavailable
from starpulse.event_log.sessions import lines as session_lines
from starpulse.event_log.sessions import tasks as session_tasks
from starpulse.event_log.state.bucket import Bucket
from starpulse.event_log.tasks.incident_scope import token
from starpulse.pulls.adapters.outbound.pulls import stored_head
from starpulse.runtime.sessions.delivery import (
    TaskReads,
    held_back,
    keep_told,
    line_for,
    only_waiting,
    passes_over,
    told_to,
    worth_telling,
)
from starpulse.runtime.sessions.inboxless import unsent
from starpulse.sessions.identity import halted
from starpulse.views.ports.services import Collected

if TYPE_CHECKING:  # annotation only
    from sqlalchemy import Engine

    from starpulse.board.model.board_feed import BoardFeed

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


def _waiting(
    config: Any, frozen: Callable[[str], bool]
) -> tuple[Callable[[str], bool], Callable[[str], tuple[list[Event], Callable[[], None]]]]:
    """Over one connection: whether anything waits on the consumer `name`, and up to 100 of the events that do, less what
    `frozen` holds, with the call that marks them delivered."""
    stream = f"starpulse-{config.bridge.board}"
    link = Publisher(f"nats://127.0.0.1:{config.bridge.port}", stream, stream_subjects(config.bridge.board))
    mailbox, consumers = JetStreamMailbox(link, stream), Consumers(link, stream)

    def waits(name: str) -> bool:
        info = consumers.info(name)
        # asked first: a fetch of nothing waits out its timeout, and a hook asks at every tool call
        return bool(info and subscription_of(info).filters and (info.num_pending or info.num_ack_pending))

    def take(name: str) -> tuple[list[Event], Callable[[], None]]:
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
                logger.warning("the messages of session %s will be sent again: %s", name, exc)

        return fetched.events, delivered

    return waits, take


def _nothing() -> None:
    pass


def collectors(
    config: Any, engine: Engine, feed: BoardFeed, state: Bucket, frozen: Callable[[str], bool]
) -> tuple[Callable[[str], Collected], Callable[[str], tuple[str, Callable[[], None]]]]:
    """The two collectors over the `[bridge]` server's events stream, none with anything for a session no subscription
    made a consumer for. Both raise `Unavailable` when the server does not answer. Messages never marked delivered wait
    for the next call, once the server's ack wait has passed, and so does feedback on a task that is `frozen`.

    The first is what a session asks for: up to 100 messages a call. The second is the one text of what waits for a
    session in its turn, less what the bridge's route would not send it, and the call that marks it delivered: nothing
    while the task actor holds lines for it or a freeze halts it, which leaves its events waiting."""
    waits, take = _waiting(config, frozen)
    reads = TaskReads(lambda: feed)
    harnesses = config.session_harnesses()
    waiting = only_waiting(lambda: feed)

    def collect(session: str) -> Collected:
        name = token(session)
        if not waits(name):
            return Collected([], _nothing)
        events, delivered = take(name)
        return Collected([_message(event) for event in events if not passes_over(event)], delivered)

    def turn(session: str) -> tuple[str, Callable[[], None]]:
        name = token(session)
        # the consumer is asked first, as most tool calls find nothing and these two reads take every held row and task
        if not waits(name) or unsent(state, session, reads.keeps_lines) or halted(feed, [session]):
            return "", _nothing
        events, delivered = take(name)
        if not events:
            return "", _nothing
        sent = worth_telling(
            events,
            told_to(state, name),
            session,
            # a session with no row yet is told as the configured harness's
            harnesses[session_tasks.harness_bound(engine, session) or config.harness],
            feed.roles,
            quiet=config.bridge.quiet_moves,
            quiet_checks=config.bridge.quiet_checks,
            head=lambda repo, number: stored_head(engine, repo, number),
            lane_of=reads.lane_of,
            standing=reads.standing,
            open_pull=reads.open_pull,
            closed=reads.closed,
            waiting=partial(waiting, session),
        )
        lines = {
            line.subject: line.text for line in map(line_for, sent)
        }  # the newest of each, as a notifier posts them
        if not lines:
            delivered()
            return "", _nothing

        uncounted = {
            line.subject: (line.text, line.payload, line.asked)
            for event, line in zip(sent, map(line_for, sent), strict=True)
            if session_lines.MACHINE in event.origins  # no notifier posts it, so it is counted from here
        }

        def told() -> None:
            delivered()
            keep_told(state, name, sent)
            if uncounted:
                prompted.had(state, session, uncounted)
                uncounted.clear()  # a repeated answer marks them again
            logger.info("session %s: %s given in its turn", session, ", ".join(lines))

        return automated("\n".join(lines.values())), told

    return collect, turn
