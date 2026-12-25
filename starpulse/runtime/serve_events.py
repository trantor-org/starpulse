"""The `serve` events a deploy waits on after it restarts StarPulse, instead of polling `GET /api/health`.

Each start of `serve`, and each `starpulse reload` of it, notes its wall-clock time in `RESTARTED_ENV`, which the children
it starts inherit; a re-exec that adopts the reload's children keeps it. The Page API child publishes
`starpulse.<board>.serve.ready` (`{restarted, ready}`) once its readiness report (`runtime.readiness`) first holds, and
`serve` publishes `starpulse.<board>.serve.crashed` (`{restarted, at, worker, code}`) when a worker exits non-zero soon
after it started. Both go straight to the bridge's NATS server, whose board stream keeps them, so a deploy that subscribes
late still reads them, and neither needs the bridge context running. A rehearsal publishes neither: its server is not live.
`starpulse wait-ready` is the wait as a command.
"""

import argparse
import asyncio
import json
import logging
import os
import threading
import time
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import nats
from nats.errors import Error as NatsError
from nats.js.api import ConsumerConfig, DeliverPolicy

from starpulse.bridge.incident_publish import MSG_ID
from starpulse.runtime.config import rehearsing
from starpulse.runtime.config_file import bridge_settings, discover
from starpulse.runtime.hold import RESTARTED_ENV

__all__ = ["CRASHED", "READY", "await_event"]

logger = logging.getLogger(__name__)

READY, CRASHED = "ready", "crashed"
#: Seconds between a starting Page API's reads of its own readiness, until it holds.
CHECK_S = 0.5
#: The variable systemd sets to the unit's invocation in the processes it starts, which each event carries as `unit`.
UNIT_ENV = "INVOCATION_ID"
#: Tries of a publish, a second apart: the NATS child can start after the Page API.
PUBLISH_TRIES = 60
TIMEOUT_S = 5


def subject(board: str, event: str = "*") -> str:
    return f"starpulse.{board}.serve.{event}"


def restarted(environ: Mapping[str, str], adopted: Mapping[str, Any], now: float | None = None) -> str:
    """The restart time of this image of `serve`: the reload's, inherited, when it adopts that reload's children; now otherwise."""
    inherited = environ.get(RESTARTED_ENV)
    return inherited if adopted and inherited else str(time.time() if now is None else now)


def publish(port: int, board: str, event: str, body: dict[str, Any], msg_id: str) -> None:
    """Publish `body` as `serve.<event>` and wait for the board stream's ack. Raises a `nats.errors.Error`, `OSError` or
    `TimeoutError` of a server that does not answer."""

    async def send() -> None:
        client = await nats.connect(f"nats://127.0.0.1:{port}", connect_timeout=TIMEOUT_S, allow_reconnect=False)
        try:
            data = json.dumps(body).encode()
            await client.jetstream().publish(subject(board, event), data, timeout=TIMEOUT_S, headers={MSG_ID: msg_id})
        finally:
            await client.close()

    asyncio.run(send())


def _publish_tries(port: int, board: str, event: str, body: dict[str, Any], msg_id: str, stop: threading.Event) -> None:
    for _ in range(PUBLISH_TRIES):
        try:
            publish(port, board, event, body, msg_id)
            return
        except (NatsError, OSError, TimeoutError) as exc:
            failure = exc
        if stop.wait(1.0):  # adr-exempt: retry
            return
    logger.warning("serve: the %s event was not published: %s", event, failure)


def _holds(report: Callable[[], dict[str, Any]]) -> bool:
    try:
        return bool(report()["ready"])
    except Exception:
        logger.debug("serve: readiness not read", exc_info=True)
        return False


def watch_ready(
    report: Callable[[], dict[str, Any]],
    port: int,
    board: str,
    restart: str,
    stop: threading.Event,
    unit: str | None = None,
    clock: Callable[[], float] = time.time,
) -> None:
    """Publish `ready` once `report` first holds, unless `stop` is set first."""
    while not _holds(report):
        if stop.wait(CHECK_S):
            return
    body = {"restarted": float(restart), "ready": clock(), "unit": unit}
    _publish_tries(port, board, READY, body, f"{READY}-{restart}", stop)


def announce_ready(
    report: Callable[[], dict[str, Any]],
    port: int,
    board: str,
    stop: threading.Event,
    environ: Mapping[str, str] = os.environ,
) -> threading.Thread | None:
    """Start the thread that publishes this Page API's `ready`; none in a rehearsal or a server `serve` did not start."""
    if (restart := environ.get(RESTARTED_ENV)) is None or rehearsing():
        return None
    thread = threading.Thread(
        target=watch_ready,
        args=(report, port, board, restart, stop, environ.get(UNIT_ENV)),
        name="serve-ready",
        daemon=True,
    )
    thread.start()
    return thread


def announce_crash(
    port: int,
    board: str,
    worker: str,
    code: int,
    environ: Mapping[str, str] = os.environ,
    clock: Callable[[], float] = time.time,
) -> None:
    """Publish that `worker` exited with `code` soon after this start, on a thread of its own so the caller never waits."""
    if (restart := environ.get(RESTARTED_ENV)) is None or rehearsing():
        return
    body = {"restarted": float(restart), "at": clock(), "worker": worker, "code": code, "unit": environ.get(UNIT_ENV)}
    threading.Thread(
        target=_publish_tries,
        args=(port, board, CRASHED, body, f"{CRASHED}-{restart}-{worker}", threading.Event()),
        name="serve-crashed",
        daemon=True,
    ).start()


def await_event(
    port: int,
    board: str,
    after: float,
    left: Callable[[], str | None],
    unit: str | None = None,
    tick: float = 2.0,
) -> dict[str, Any]:
    """The first `ready` or `crashed` event of a start at or after `after`, as its body with `event` naming it, kept
    before the call or published during it; `{"event": "left", "why": ...}` once `left`, asked every `tick` seconds
    while no such event arrives, names why the wait cannot end in one. With `unit`, only the events of that systemd
    invocation count, so another `serve` publishing on the same server and board never ends the wait. A server that does
    not answer (`serve` restarting its NATS child) is connected to again."""
    url, stream = f"nats://127.0.0.1:{port}", f"starpulse-{board}"
    since = datetime.fromtimestamp(after, UTC)
    config = ConsumerConfig(deliver_policy=DeliverPolicy.BY_START_TIME, opt_start_time=since)

    async def follow() -> dict[str, Any] | None:
        client = await nats.connect(url, connect_timeout=TIMEOUT_S, allow_reconnect=False)
        try:
            sub = await client.jetstream().subscribe(
                subject(board), stream=stream, ordered_consumer=True, config=config
            )
            while True:
                try:
                    message = await sub.next_msg(timeout=tick)
                except TimeoutError:
                    if (why := left()) is not None:
                        return {"event": "left", "why": why}
                    continue
                body = json.loads(message.data)
                if float(body.get("restarted", 0)) >= after and unit in (None, body.get("unit")):
                    return {"event": message.subject.rsplit(".", 1)[-1], **body}
        finally:
            await client.close()

    async def wait() -> dict[str, Any]:
        while True:
            try:
                if (found := await follow()) is not None:
                    return found
            except (NatsError, OSError) as exc:
                logger.info("serve events: %s not followed, connecting again: %s", url, exc)
                if (why := left()) is not None:
                    return {"event": "left", "why": why}
                await asyncio.sleep(tick)  # adr-exempt: retry

    return asyncio.run(wait())


def main(argv: list[str] | None = None) -> int:
    """`starpulse wait-ready`: print the first `ready` or `crashed` event of a start at or after `--after` and exit 0 for
    `ready`, 1 for `crashed`. It has no deadline: the caller, which can see the service, ends it."""
    parser = argparse.ArgumentParser(prog="starpulse wait-ready", description="wait for a restarted serve to be ready")
    parser.add_argument("--config", type=Path, help="the starpulse.toml, as `serve` reads it")
    parser.add_argument("--after", type=float, required=True, help="the epoch second the restart began")
    parser.add_argument("--unit", help="count only the serve of this systemd invocation id")
    args = parser.parse_args(argv)
    try:
        bridge = bridge_settings(discover(args.config))
    except (OSError, ValueError) as exc:
        parser.error(f"config unreadable: {exc}")
    event = await_event(bridge.port, bridge.board, args.after, lambda: None, args.unit)
    print(json.dumps(event))
    return 0 if event["event"] == READY else 1
