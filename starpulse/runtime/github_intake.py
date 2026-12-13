"""The `github` adapter on the shared receiver, started in the `pulls` worker: the receiver, its consumers and the
start-up redelivery, which share the task actor's process because a merge or a finished main checks run it learns of
wakes the actor in place (`merged`, `checked`).

The receiver takes the address `serve` holds for it (`listening`) or the adapter's `host` and `port`. Its consumers
(`events`, `pulls`, `pull-reads`) and the relay's durable consumer are created on the `intake` stream before the route
accepts a POST; the cursors and ETags of the reads live in the `github-reads` bucket, the redelivery's pass in `github`.
"""

import logging
import os
import socket
import threading
import time
from collections.abc import Callable
from functools import partial
from typing import Any

from starpulse.event_log.head_rollups import last_rollup
from starpulse.event_log.stream import Unavailable
from starpulse.event_log.wake import StopEvent
from starpulse.github.adapters.inbound.head_checks import MACHINE as CHECKS_MACHINE
from starpulse.github.adapters.inbound.head_checks import HeadChecks
from starpulse.github.adapters.inbound.redeliver import redeliver_on_start
from starpulse.github.adapters.outbound.app_jwt import app_jwt
from starpulse.github.adapters.outbound.head_reader import GitHubReader
from starpulse.github.adapters.outbound.kv_cursors import KvCursors
from starpulse.github.adapters.outbound.rest import connect, connect_client
from starpulse.github.ports.events import Ingest, Links
from starpulse.intake import core
from starpulse.pulls.adapters.inbound.github_intake import GitHubAdapter
from starpulse.pulls.adapters.outbound.pull_reads import PullReads, kept_required
from starpulse.pulls.adapters.outbound.pulls import PullStore
from starpulse.runtime import buckets

__all__ = ["start"]

log = logging.getLogger(__name__)

#: Seconds between tries to open the receiver while its NATS server or address is not there.
RETRY_S = 2.0


def start(
    config: Any,
    engine: Any,
    stop: StopEvent,
    store: PullStore,
    ingest: Ingest,
    links: Links,
    merged: Callable[[float], None],
    checked: Callable[[], None],
    listening: socket.socket | None = None,
) -> None:
    """Serve the `github` adapter until `stop` is set, which closes the receiver and ends the consumers. Raises
    `ValueError` without the adapter's secret in the environment. The receiver opens on a thread of its own, which tries
    again every `RETRY_S` while the NATS server does not answer or the address is taken, so the worker's other loops run
    meanwhile and a server that starts after the worker costs a wait, not a restart."""
    settings = config.github
    if not os.environ.get(settings.secret_env):
        raise ValueError(f"github: the environment variable {settings.secret_env} holds no webhook secret")

    def open_receiver() -> None:
        while not stop.is_set():
            try:
                held = listening.dup() if listening is not None else None  # a failed try closes the socket it was given
                _serve(config, engine, stop, store, ingest, links, merged, checked, held)
            except (Unavailable, OSError) as exc:
                log.warning("github start: the receiver is not open yet (%s); trying again in %.0f s", exc, RETRY_S)
                stop.wait(RETRY_S)
            else:
                return

    threading.Thread(target=open_receiver, name="github-intake", daemon=True).start()


def _serve(
    config: Any,
    engine: Any,
    stop: StopEvent,
    store: PullStore,
    ingest: Ingest,
    links: Links,
    merged: Callable[[float], None],
    checked: Callable[[], None],
    listening: socket.socket | None = None,
) -> None:
    """Open the receiver and its consumers once. Raises `OSError` when the address is taken and `Unavailable` while the
    NATS server does not answer."""
    settings = config.github
    secret = os.environ[settings.secret_env]
    bucket = buckets.github_reads(config)
    cursors = KvCursors(bucket)
    env = settings.reconcile_token_env
    reads = (
        PullReads(connect_client(lambda: os.environ.get(env or ""), app_jwt, caller="pull_deliveries"), cursors)
        if env
        else None
    )
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    publishes_checks = any(CHECKS_MACHINE in p.machines for p in config.producers if p.name == "github")
    checks = (
        HeadChecks(
            GitHubReader(connect(token, caller="consumer")),
            published=partial(last_rollup, engine),
            head_required=settings.required_of_head,
        )
        if publishes_checks
        else None
    )

    def kept(repository: str, base: str, head_ref: str) -> frozenset[str]:
        return kept_required(cursors, repository, base) | settings.required_of_head(repository, head_ref)

    adapter = GitHubAdapter(
        settings,
        secret.encode(),
        ingest,
        links,
        store,
        reads=reads,
        checks=checks,
        merged=merged,
        checked=checked,
        kept=kept,
    )
    try:
        running = core.start(
            buckets.url(config),
            [adapter],
            engine,
            host=settings.host,
            port=settings.port,
            listening=listening,
        )
    except BaseException:  # `open_receiver` tries again, and each try opens a bucket of its own
        bucket.close()
        raise
    stop.listen(running.stop)
    if env:
        client = connect_client(lambda: os.environ.get(env), app_jwt, caller="redeliver")
        args = (client, buckets.github(config), time.time())
        threading.Thread(target=redeliver_on_start, args=args, name="github-redeliver", daemon=True).start()
    else:
        log.warning("github start: no reconcile_token_env, so no failed delivery is redelivered")
