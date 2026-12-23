"""`subscribe` and `unsubscribe` ask the bridge to change a session's consumer, so the bridge alone writes it.

A read-then-write of the consumer from the CLI raced the bridge's own grants: the later write dropped the earlier
change, and JetStream offers no conditional consumer update to refuse a stale read. The CLI instead sends a core NATS
request on `starpulse-bridge.<board>.subscription`, a subject outside the board's stream so JetStream neither stores nor
acknowledges it, and the bridge applies it under the lock its tail's grants take (`Subscriber.change`). With no bridge
running, nothing answers and the request is `Unavailable`.

`starpulse-bridge.<board>.metrics` is asked the same way: the bridge answers with its metrics text, which the Page API
reads per scrape (`metrics_of`), empty when nothing answers.
"""

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable, Mapping
from types import MappingProxyType
from typing import Any

import nats
from nats.errors import Error as NatsError
from nats.js.errors import BadRequestError

from starpulse.bridge.publisher import Unavailable, log_nats_error
from starpulse.bridge.subscriptions import explicit_subject

# Only the bridge serves: a client that asks it pays for no event log or database.
lazy from starpulse.bridge.subscriber import Subscriber
lazy from starpulse.event_log.wake import StopEvent

logger = logging.getLogger(__name__)

_TIMEOUT_S = 5.0
#: A scrape waits this long, so a stopped bridge does not hold `/metrics` past Prometheus' own timeout.
_SCRAPE_TIMEOUT_S = 2.0


def subject(board: str) -> str:
    return f"starpulse-bridge.{board}.subscription"


def metrics_subject(board: str) -> str:
    return f"starpulse-bridge.{board}.metrics"


async def _request(url: str, to: str, body: bytes, connect_s: float, reply_s: float, **options: Any) -> bytes:
    # `allow_reconnect=False` still retries a refused first connect for two minutes, so the wait for it is bounded here.
    async with asyncio.timeout(connect_s):
        client = await nats.connect(url, connect_timeout=connect_s, allow_reconnect=False, **options)
    try:
        return (await client.request(to, body, timeout=reply_s)).data
    finally:
        await client.close()


def metrics_of(url: str, board: str) -> Callable[[], str]:
    """The bridge's metrics text, asked of it on each call; empty when the server or the bridge does not answer."""

    def read() -> str:
        try:
            # connect and reply share one scrape's time
            exchange = _request(
                url, metrics_subject(board), b"", _SCRAPE_TIMEOUT_S, _SCRAPE_TIMEOUT_S, error_cb=log_nats_error
            )
            return asyncio.run(asyncio.wait_for(exchange, _SCRAPE_TIMEOUT_S)).decode()
        except (NatsError, OSError, TimeoutError) as exc:
            logger.warning("bridge: its metrics did not answer: %s: %s", type(exc).__name__, exc)
            return ""

    return read


def _call(url: str, board: str, request: dict[str, Any]) -> dict[str, Any]:
    try:
        answer = json.loads(
            asyncio.run(_request(url, subject(board), json.dumps(request).encode(), _TIMEOUT_S, _TIMEOUT_S * 3))
        )
    except (NatsError, OSError, TimeoutError) as exc:
        raise Unavailable(f"{type(exc).__name__}: {exc}") from exc
    if "unavailable" in answer:
        raise Unavailable(answer["unavailable"])
    if "error" in answer:
        raise ValueError(answer["error"])
    return answer


def ask(url: str, board: str, session: str, subjects: list[str], add: bool) -> dict[str, Any]:
    """The bridge's answer to adding `subjects` to `session`'s consumer, or removing them: `changed` and `subjects`.

    `Unavailable` when the server or the bridge does not answer, `ValueError` when the bridge refuses the change.
    """
    return _call(url, board, {"session": session, "subjects": subjects, "add": add})


def ask_default(url: str, board: str, session: str) -> dict[str, Any]:
    """The bridge's answer to subscribing `session` to every incident, as every session is: `changed`; raises as `ask`."""
    return _call(url, board, {"session": session, "default": True})


def answer(board: str, subscriber: Subscriber, data: bytes) -> bytes:
    """Apply one request to the subscriber and say what happened; a malformed or refused one changes nothing."""
    try:
        request = json.loads(data)
        if not isinstance(request, dict):
            raise ValueError("a request must be a JSON object")
        if request.get("default") is True:
            if not isinstance(request["session"], str):
                raise ValueError("session must be a string")
            return json.dumps({"changed": subscriber.register(request["session"])}).encode()
        session, items, add = request["session"], request["subjects"], request["add"]
        if not (isinstance(session, str) and isinstance(add, bool) and isinstance(items, list)):
            raise ValueError("session must be a string, subjects a list and add a boolean")
        if not all(isinstance(item, str) for item in items):
            raise ValueError("subjects must be strings")
        changed, filters = subscriber.change(session, [explicit_subject(board, item) for item in items], add)
        reply: dict[str, Any] = {"changed": changed, "subjects": filters}
    except Unavailable as exc:
        reply = {"unavailable": str(exc)}
    except (ValueError, KeyError, TypeError, BadRequestError) as exc:
        reply = {"error": str(exc)}
    return json.dumps(reply).encode()


def _with_body(callback: Callable[[bytes], None]) -> Callable[[Any], Awaitable[None]]:
    async def receive(message: Any) -> None:
        callback(message.data)

    return receive


def serve(
    url: str,
    board: str,
    subscriber: Subscriber,
    stop: StopEvent,
    metrics: Callable[[], str] = lambda: "",
    subject_callbacks: Mapping[str, Callable[[bytes], None]] = MappingProxyType({}),
) -> None:
    """Answer requests until `stop` is set; a server that is down delays the start, and the client resubscribes on reconnect.

    Each core subject of `subject_callbacks` is subscribed beside them, its callback given the body of every message.
    """
    asyncio.run(_serve(url, board, subscriber, stop, metrics, subject_callbacks))


async def _serve(
    url: str,
    board: str,
    subscriber: Subscriber,
    stop: StopEvent,
    metrics: Callable[[], str],
    subject_callbacks: Mapping[str, Callable[[bytes], None]],
) -> None:
    loop = asyncio.get_running_loop()

    async def respond(msg: Any) -> None:
        await msg.respond(await loop.run_in_executor(None, answer, board, subscriber, msg.data))

    async def scrape(msg: Any) -> None:
        await msg.respond(metrics().encode())

    # With no reconnect limit, `connect` retries a down server until it answers; `stop` cancels it.
    connecting = asyncio.ensure_future(
        nats.connect(url, connect_timeout=_TIMEOUT_S, max_reconnect_attempts=-1, error_cb=log_nats_error)
    )
    stopped = loop.run_in_executor(None, stop.wait)
    await asyncio.wait({connecting, stopped}, return_when=asyncio.FIRST_COMPLETED)
    if not connecting.done():
        connecting.cancel()
        return
    client = connecting.result()
    try:
        for name, callback in subject_callbacks.items():
            await client.subscribe(name, cb=_with_body(callback))
        await client.subscribe(subject(board), cb=respond)
        await client.subscribe(metrics_subject(board), cb=scrape)
        await stopped
    finally:
        await client.close()
