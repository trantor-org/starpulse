"""A session's ask that the task actor link a pull request to its task, and the wait for the actor's answer."""

import asyncio
import json
from typing import Any

import nats
from nats.errors import Error as NatsError

from starpulse.bridge import ingest
from starpulse.bridge.publisher import Unavailable, log_nats_error
from starpulse.contracts.adapters import CloudEvent
from starpulse.event_log import link_events

#: How long the actor has to answer before the link is unconfirmed.
WAIT_S = 10.0
_SERVER_S = 5.0


def ask(
    url: str, board: str, token: str, source: str, data: dict[str, Any], *, wait_s: float = WAIT_S
) -> tuple[str, dict[str, Any]]:
    """Publish the ask `data` as producer `source` and return the answer naming it: its event (`link_events.WRITTEN` or
    `REFUSED`) and data. Raises `Unavailable` when the server does not take the ask, and `TimeoutError` when no answer
    comes within `wait_s`."""
    return asyncio.run(_ask(url, board, token, CloudEvent(source=source, type=link_events.EVENT, data=data), wait_s))


async def _ask(url: str, board: str, token: str, event: CloudEvent, wait_s: float) -> tuple[str, dict[str, Any]]:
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
            for answer in (
                link_events.WRITTEN,
                link_events.REFUSED,
            ):  # subscribed before the publish, so none is missed
                await client.subscribe(f"starpulse.{board}.task.*.{answer}", cb=receive)
            await client.flush()
            headers = {
                "Authorization": f"Bearer {token}",
                "Content-Type": ingest.CONTENT_TYPE,
                "Nats-Msg-Id": f"{event.source}/{event.id}",
            }
            await client.jetstream().publish(
                ingest.subject(board), json.dumps(event.wire()).encode(), headers=headers, timeout=_SERVER_S
            )
        except (NatsError, OSError, TimeoutError) as exc:
            raise Unavailable(f"{type(exc).__name__}: {exc}") from exc
        return await asyncio.wait_for(answered, wait_s)
    finally:
        if client is not None:
            await client.close()
