"""The publish of an incident, `incident.<type>.<key>`, to the bridge's NATS server: the task actor's for an incident it
opened, and the board-down finder's straight from the CLI."""

import asyncio

import nats

from starpulse.bridge.subjects import wake_subject

TIMEOUT_S = 5.0


def publish_incident(port: int, board: str, subject: str, body: bytes) -> None:
    """One core NATS publish to the server on `port`, then an empty wake on `board`'s wake subject over the same
    connection, so the bridge's delivery looks for the incident once it is stored; flushed, so both left this process. No
    stream or consumer is needed, so it works whenever the server listens, with StarPulse's API down. Raises the
    `nats.errors.Error`, `OSError` or `TimeoutError` of a server that does not answer."""

    async def send() -> None:
        client = await nats.connect(f"nats://127.0.0.1:{port}", connect_timeout=TIMEOUT_S, allow_reconnect=False)
        try:
            await client.publish(subject, body)
            await client.publish(wake_subject(board))
            await client.flush(timeout=TIMEOUT_S)
        finally:
            await client.close()

    asyncio.run(send())
