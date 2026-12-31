"""The shared intake receiver, started in the `pulls` worker with what its enabled adapters put on it: the `github`
adapter's `/ingest/github` route and consumers, and the `claude_code` adapter's OTLP and hook routes.

The receiver takes the socket `serve` holds for it (`listening`) or `Config.receiver_address`. The `github` consumers
(`events`, `pulls`, `pull-reads`) and the relay's durable consumer are created on the `intake` stream before the route
accepts a POST, and the OTel `session-ledger` consumer (run by the `contexts` child) before the OTLP route does. It runs
in the task actor's process because a merge or a finished main checks run the GitHub adapter learns of wakes the actor in
place (`merged`, `checked`). The cursors and ETags of the adapter's reads live in the `github-reads` bucket, the
redelivery's pass in `github`.
"""

import logging
import os
import socket
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from functools import cache, partial
from typing import Any

from starpulse.board.adapters.native.board import NativeBoard
from starpulse.bridge.following.intake import Intake
from starpulse.event_log.log.event_log import EventLog
from starpulse.event_log.metrics import series
from starpulse.event_log.outbox.stream import Unavailable
from starpulse.event_log.wakes.wake import StopEvent
from starpulse.github.adapters.inbound.github_intake import GitHubAdapter
from starpulse.github.adapters.inbound.head_checks import MACHINE as CHECKS_MACHINE
from starpulse.github.adapters.inbound.head_checks import HeadChecks
from starpulse.github.adapters.inbound.redeliver import RedeliverOnArrival, app_client, redeliver_on_start
from starpulse.github.adapters.outbound.app_jwt import app_jwt
from starpulse.github.adapters.outbound.github import GITHUB_MACHINES
from starpulse.github.adapters.outbound.head_reader import GitHubReader
from starpulse.github.adapters.outbound.kv_cursors import KvCursors
from starpulse.github.adapters.outbound.local_merges import LocalMerges
from starpulse.github.adapters.outbound.pull.reads import KeptReader, PullReads, kept_required
from starpulse.github.adapters.outbound.pull.store import last_standing
from starpulse.github.adapters.outbound.rest import Client, Reply, connect, connect_client
from starpulse.github.ports.events import EveryLink, Ingest
from starpulse.harness.adapters.inbound import claude_code
from starpulse.intake.receiving import core
from starpulse.intake.receiving.port import Adapter, Halted
from starpulse.intake.telemetry import otel
from starpulse.pulls.adapters.outbound.pulls import PullStore
from starpulse.runs.adapters.inbound.cloudevents import CloudEventsIngest
from starpulse.runs.adapters.inbound.ingest import tokens as ingest_tokens
from starpulse.runs.adapters.inbound.producer_intake import (
    JOB,
    JOB_DATA,
    JOB_TYPES,
    ProducerIntake,
)
from starpulse.runtime.collaborators import buckets
from starpulse.runtime.serving.listen import bound_to
from starpulse.runtime.sessions import reports
from starpulse.runtime.workers.pull_labels import pull_labeller
from starpulse.views.adapters.outbound.process_metrics import process_gauges

__all__ = ["check", "start"]

log = logging.getLogger(__name__)

#: Seconds between tries to open the receiver while its NATS server or address is not there.
RETRY_S = 2.0


def until_stopped(client: Client, stopped: Callable[[], bool]) -> Client:
    """`client`, refusing each request once `stopped`: a push read makes a request per open pull request, and the stop that waits
    for it to end would otherwise wait out the supervisor's grace, so the message goes back to the stream (`Halted`) instead."""

    def send(method: str, path: str, etag: str | None) -> Reply:
        if stopped():
            raise Halted(path)
        return client(method, path, etag)

    return send


def check(config: Any, events: EventLog) -> None:
    """Raise `ValueError` where the config and this process's environment would keep the receiver from opening: no
    `github` secret, or a producer's token unset. It opens nothing, so a standby worker asks before its predecessor ends."""
    if config.github and not os.environ.get(config.github.secret_env):
        raise ValueError(f"github: the environment variable {config.github.secret_env} holds no webhook secret")
    _producers(config, events, {})


def start(
    config: Any,
    events: EventLog,
    stop: StopEvent,
    store: PullStore,
    ingest: Ingest,
    links: EveryLink,
    merged: Callable[[float], None],
    checked: Callable[[], None],
    listening: socket.socket | None = None,
    machines: Mapping[str, dict] | None = None,
    board: NativeBoard | None = None,
    tasks_for: Callable[[str, int], Sequence[str]] | None = None,
    turn_end: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
) -> None:
    """Serve the receiver until `stop` is set, which closes it and ends the consumers; with no `github` table it deletes the
    adapter's consumers too, and with neither a `claude_code` nor a sender adapter either it opens no receiver.
    `machines` are the machines the sender adapters' events are checked against; `board` and `tasks_for` mirror the
    `merge_label` of a pull request onto its tasks; `turn_end` answers a session ending its turn. Raises `ValueError` without the
    `github` adapter's secret in the environment. The receiver opens on a thread of its own, which tries again every
    `RETRY_S` while the NATS server does not answer or the address is taken,
    so the worker's other loops run meanwhile and a server that starts after the worker costs a wait, not a restart."""
    check(config, events)
    if not config.github:
        _retire(config, stop)
        if not (config.claude_code or config.producer_intakes):
            return

    if listening is not None and not bound_to(listening, *config.receiver_address):
        # held for an address the adapter's row no longer names: nothing accepts on it, and this copy would keep the
        # address from the bind below for as long as this child lives, refusing every post meanwhile
        listening.close()
        listening = None

    labelled = (
        pull_labeller(config.merge_label, board, tasks_for, _labels_on())
        if config.github and config.merge_label and board and tasks_for
        else None
    )

    def open_receiver() -> None:
        publisher = cache(otel.publisher)  # one NATS client across the tries: a failed one is not kept
        while not stop.is_set():
            try:
                held = listening.dup() if listening is not None else None  # a failed try closes the socket it was given
                _serve(
                    config,
                    events,
                    stop,
                    store,
                    ingest,
                    links,
                    merged,
                    checked,
                    publisher,
                    held,
                    machines or {},
                    labelled,
                    turn_end,
                )
            except (Unavailable, OSError) as exc:
                log.warning("intake start: the receiver is not open yet (%s); trying again in %.0f s", exc, RETRY_S)
                stop.wait(RETRY_S)
            else:
                return

    threading.Thread(target=open_receiver, name="intake-receiver-open", daemon=True).start()


def _labels_on() -> Callable[[str, int], list[str]] | None:
    """A pull request's labels as GitHub holds them now; None with no token to read them with."""
    if not (token := os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")):
        return None
    reader = GitHubReader(connect(token, caller="consumer"))
    return lambda repository, number: [label["name"] for label in reader.pull(repository, number)["labels"]]


def _retire(config: Any, stop: StopEvent) -> None:
    """Delete the `github` consumers a disabled adapter leaves on the stream, on a thread that tries again every
    `RETRY_S` while the NATS server does not answer."""

    def delete() -> None:
        intake = Intake(buckets.url(config))  # one link across the tries: each starts a loop and a thread of its own
        while not stop.is_set():
            try:
                intake.retire("github")
            except Unavailable as exc:
                log.warning("github start: the stream is not open yet (%s); trying again in %.0f s", exc, RETRY_S)
                stop.wait(RETRY_S)
            else:
                return

    threading.Thread(target=delete, name="github-retire", daemon=True).start()


def _serve(
    config: Any,
    events: EventLog,
    stop: StopEvent,
    store: PullStore,
    ingest: Ingest,
    links: EveryLink,
    merged: Callable[[float], None],
    checked: Callable[[], None],
    publisher: Callable[[str, str], tuple[Callable[[bytes], None], Callable[[str], None]]],
    listening: socket.socket | None = None,
    machines: Mapping[str, dict] | None = None,
    labelled: Callable[[str, int, str, bool], None] | None = None,
    turn_end: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
) -> None:
    """Open the receiver and its consumers once. Raises `OSError` when the address is taken and `Unavailable` while the
    NATS server does not answer."""
    host, port = config.receiver_address
    url = buckets.url(config)
    routes = None
    if config.claude_code:
        export, end = publisher(url, config.analytics.eval_attribute)
        halted = reports.receiver_halts(config, events.engine)
        routes = claude_code.configured(config, events, export, end, buckets.state(config), turn_end, halted=halted)
    adapters: list[Adapter] = [*_producers(config, events, machines or {})]
    bucket = None
    if config.github:
        adapter, bucket = _github(config, events, stop, store, ingest, links, merged, checked, labelled)
        adapters.append(adapter)
    try:
        running = core.start(
            url,
            adapters,
            events.engine,
            host=host,
            port=port,
            listening=listening,
            routes=routes,
            exposition=_counted,
        )
    except BaseException:  # `open_receiver` tries again, and each try opens a bucket of its own
        if bucket:
            bucket.close()
        raise
    stop.listen(running.stop)
    if config.github:
        _redeliver(config)


def _counted() -> str:
    # what the `pulls` worker counts, its intake series aside, which the receiver renders itself
    return series.exposition(skip=("intake",)) + process_gauges()


def _producers(config: Any, events: EventLog, machines: Mapping[str, dict]) -> list[ProducerIntake]:
    """The sender adapters the rows enable, each with the events of the `machines` its row keeps, writing through an ingest that holds every producer's token."""
    if not config.producer_intakes:
        return []
    ingest = CloudEventsIngest(
        {p.name: p for p in config.producers},
        ingest_tokens(config.producers, os.environ),
        events,
        {**machines, **GITHUB_MACHINES},
    )
    adapters = [
        ProducerIntake(name, JOB_TYPES if name == JOB else (), ingest, JOB_DATA, ingest.kept(name))
        for name in config.producer_intakes
    ]
    return [adapter for adapter in adapters if adapter.keeps]  # one that keeps nothing has no event to take


def _github(
    config: Any,
    events: EventLog,
    stop: StopEvent,
    store: PullStore,
    ingest: Ingest,
    links: EveryLink,
    merged: Callable[[float], None],
    checked: Callable[[], None],
    labelled: Callable[[str, int, str, bool], None] | None = None,
) -> tuple[GitHubAdapter, Any]:
    """The `github` adapter and the bucket its read cursors live in."""
    settings = config.github
    secret = os.environ[settings.secret_env]
    bucket = buckets.github_reads(config)
    cursors = KvCursors(bucket)
    env = settings.reconcile_token_env
    reads = (
        PullReads(
            until_stopped(
                connect_client(lambda: os.environ.get(env or ""), app_jwt, caller="pull_deliveries"), stop.is_set
            ),
            cursors,
            LocalMerges(settings.clones),
        )
        if env
        else None
    )
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    publishes_checks = any(CHECKS_MACHINE in p.machines for p in config.producers if p.name == "github")
    checks = (
        HeadChecks(
            KeptReader(
                connect(token, caller="consumer"),
                PullReads(connect_client(lambda: token, caller="consumer"), cursors),
                fresh=True,
            ),
            published=partial(last_standing, events.engine),
            head_required=settings.required_of_head,
            summaries=settings.summaries_of,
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
        arrived=RedeliverOnArrival(app_client(env)) if env else None,
        labelled=labelled,
    )
    return adapter, bucket


def _redeliver(config: Any) -> None:
    env = config.github.reconcile_token_env
    if not env:
        log.warning("intake start: no reconcile_token_env, so no failed delivery is redelivered")
        return
    args = (app_client(env), buckets.github(config), time.time())
    threading.Thread(target=redeliver_on_start, args=args, name="github-redeliver", daemon=True).start()
