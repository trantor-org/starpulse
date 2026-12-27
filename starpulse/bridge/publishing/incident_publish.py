"""The publish of an incident, `incident.<type>.<key>`, to the bridge's NATS server: the task actor's for an incident it
opened, and the board-down finder's straight from the CLI. The task actor's answer to a session's ask goes the same way."""

import asyncio
from collections.abc import Mapping

import nats
from nats.aio.client import Client
from nats.errors import TimeoutError as NatsTimeoutError
from nats.js.errors import NoStreamResponseError, NotFoundError

from starpulse.bridge.subjects.naming import wake_subject

TIMEOUT_S = 5
#: The header JetStream drops a second message of one id by, within its duplicate window.
MSG_ID = "Nats-Msg-Id"


async def _connect(port: int) -> Client:
    # nats-py retries a refused first connection for two minutes, whatever `allow_reconnect` says
    opening = nats.connect(f"nats://127.0.0.1:{port}", connect_timeout=TIMEOUT_S, allow_reconnect=False)
    return await asyncio.wait_for(opening, TIMEOUT_S)


def publish_incident(port: int, board: str, subject: str, body: bytes) -> None:
    """Publish the incident to the server on `port`, wait for its stream to acknowledge storing it, then send an empty
    wake on `board`'s wake subject over the same connection, so the delivery pass it starts finds the incident; flushed,
    so it left this process. No stream or consumer is needed, so it works whenever the server listens, with StarPulse's
    API down. Raises the `nats.errors.Error`, `OSError` or `TimeoutError` of a server that does not answer, or of a
    stream that holds the subject and refuses or does not acknowledge the incident."""

    async def send() -> None:
        client = await _connect(port)
        try:
            stream = client.jetstream()
            try:
                await stream.publish(subject, body, timeout=TIMEOUT_S)
            except NoStreamResponseError:  # no stream and no subscriber: nothing keeps it
                pass
            except NatsTimeoutError:
                try:
                    await stream.find_stream_name_by_subject(subject)
                except NotFoundError:  # only a plain subscriber has it, and it never acknowledges
                    pass
                else:
                    raise
            await client.publish(wake_subject(board))
            await client.flush(timeout=TIMEOUT_S)
        finally:
            await client.close()

    asyncio.run(send())


def publish_direct(port: int, subject: str, body: bytes, msg_id: str, headers: Mapping[str, str]) -> None:
    """One core NATS publish of `body` on `subject`, flushed, so the stream that holds the subject stores it and drops
    the bridge's later publish of the same `msg_id`. Raises as `publish_incident` does."""

    async def send() -> None:
        client = await _connect(port)
        try:
            await client.publish(subject, body, headers={**headers, MSG_ID: msg_id})
            await client.flush(timeout=TIMEOUT_S)
        finally:
            await client.close()

    asyncio.run(send())
