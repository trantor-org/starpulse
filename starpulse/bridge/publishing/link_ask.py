"""An ask of the task actor (link a pull request to its task, adopt a session as its holder, or end a task's session), and
the wait for the actor's answer."""

import asyncio
import json
from typing import Any

import nats
from nats.errors import Error as NatsError

from starpulse.bridge.following import ingest
from starpulse.bridge.publishing.publisher import Unavailable, log_nats_error
from starpulse.contracts.events.adapter_records import CloudEvent
from starpulse.event_log.asks import link_events, session_end_requests, start_intents

__all__ = ["WAIT_S", "ask", "session_end"]

#: How long the actor has to answer before the ask is unconfirmed.
WAIT_S = 10.0
_SERVER_S = 5.0
#: The CloudEvents `type` of an ask and the answer events the actor gives it, by the ask's name.
_LINK = (link_events.EVENT, (link_events.WRITTEN, link_events.REFUSED))
_UNLINK = (link_events.UNREQUESTED, (link_events.REMOVED, link_events.REFUSED))
_START = (start_intents.EVENT, (start_intents.ADOPTED, start_intents.REFUSED))
_SESSION_END = (session_end_requests.EVENT, (session_end_requests.END, session_end_requests.KEEP))


def ask(
    url: str, board: str, token: str, source: str, data: dict[str, Any], *, wait_s: float = WAIT_S
) -> tuple[str, dict[str, Any]]:
    """Publish the link ask `data` as producer `source` and return the answer naming it: its event (`link_events.WRITTEN`
    or `REFUSED`) and data. Raises `Unavailable` when the server does not take the ask, and `TimeoutError` when no answer
    comes within `wait_s`."""
    return _send(url, board, token, source, data, wait_s, _LINK)


def unlink(
    url: str, board: str, token: str, source: str, data: dict[str, Any], *, wait_s: float = WAIT_S
) -> tuple[str, dict[str, Any]]:
    """Publish the removal ask `data` (as a link ask's) as producer `source` and return the answer naming it: its event
    (`link_events.REMOVED` or `REFUSED`) and data. Raises as `ask` does."""
    return _send(url, board, token, source, data, wait_s, _UNLINK)


def start(
    url: str, board: str, token: str, source: str, data: dict[str, Any], *, wait_s: float = WAIT_S
) -> tuple[str, dict[str, Any]]:
    """Publish the start intent `data` (the `task` and the `session` that starts it) as producer `source` and return the
    answer naming it: its event (`start_intents.ADOPTED` or `REFUSED`) and data. Raises as `ask` does."""
    return _send(url, board, token, source, data, wait_s, _START)


def session_end(
    url: str, board: str, token: str, source: str, data: dict[str, Any], *, wait_s: float = WAIT_S
) -> tuple[str, dict[str, Any]]:
    """Publish the signal that a task's session looks ready to end (the `task`, `idle` and, once the operator wrote,
    `operator_at`) as producer `source` and return the answer naming it: its event (`session_end_requests.END` or `KEEP`)
    and data, whose `reason` and `until` say why it is kept and for how long. Raises as `ask` does."""
    return _send(url, board, token, source, data, wait_s, _SESSION_END)


def _send(
    url: str,
    board: str,
    token: str,
    source: str,
    data: dict[str, Any],
    wait_s: float,
    kind: tuple[str, tuple[str, ...]],
) -> tuple[str, dict[str, Any]]:
    event, answers = kind
    return asyncio.run(_ask(url, board, token, CloudEvent(source=source, type=event, data=data), answers, wait_s))


async def _ask(
    url: str, board: str, token: str, event: CloudEvent, answers: tuple[str, ...], wait_s: float
) -> tuple[str, dict[str, Any]]:
    answered: asyncio.Future[tuple[str, dict[str, Any]]] = asyncio.get_running_loop().create_future()

    async def receive(message: Any) -> None:
        fields = json.loads(message.data)["fields"]
        data = fields.get("data") or {}
        if data.get("request") == event.id and not answered.done():
            answered.set_result((fields["event"], data))

    client = None
    try:
        try:
            # bounded here: `nats-py` retries a refused first connection for two minutes, whatever `allow_reconnect` says
            client = await asyncio.wait_for(
                nats.connect(url, connect_timeout=_SERVER_S, allow_reconnect=False, error_cb=log_nats_error), _SERVER_S
            )
            for answer in answers:  # subscribed before the publish, so none is missed
                await client.subscribe(f"starpulse.{board}.task.*.{answer}", cb=receive)
            await client.flush()
            headers = {
                "Authorization": f"Bearer {token}",
                "Content-Type": ingest.CONTENT_TYPE,
                "Nats-Msg-Id": f"{event.source}/{event.id}",
            }
            wire = event.wire()
            await client.jetstream().publish(
                ingest.event_subject(board, wire), json.dumps(wire).encode(), headers=headers, timeout=_SERVER_S
            )
        except (NatsError, OSError, TimeoutError) as exc:
            raise Unavailable(f"{type(exc).__name__}: {exc}") from exc
        return await asyncio.wait_for(answered, wait_s)
    finally:
        if client is not None:
            await client.close()
