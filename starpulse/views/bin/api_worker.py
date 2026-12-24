"""`starpulse worker api`: the Page API as its own process, a child `serve` supervises.

`serve` binds the listening socket and hands it to this child on the descriptor `STARPULSE_LISTEN_FD` names
(`Host.listen_fd_env`), so a connection made while the child is being replaced waits in the
socket's backlog for the next one rather than being refused. The child builds the page as `serve` once did: it reads the
Board from the read model the Board child folds and starts no adapter watcher. Started by hand, without a handed
socket, it binds `--host` and `--port` itself.

`SIGTERM` finishes the requests it took (`PageServer.run`); a config change replaces
the process, as the page is built from the whole config once.
"""

import argparse
import dataclasses
import fcntl
import gc
import json
import logging
import os
import shutil
import socket
import tempfile
import threading
import time
from collections.abc import Callable, Mapping, MutableMapping
from functools import partial
from pathlib import Path
from typing import Any

lazy from sqlalchemy.engine import make_url

from starpulse.board.adapters import project_machines
from starpulse.board.adapters.alert_owner_metrics import alert_owner_exposition
from starpulse.board.adapters.display_settings import DisplaySettings, board_keeps
from starpulse.board.adapters.flow_aggregates import metrics_of as flow_aggregates_metrics_of
from starpulse.board.adapters.holder_idle import dispatcher, teller
from starpulse.board.adapters.native import DEFAULT_PATH
from starpulse.board.model import declared_views
from starpulse.bridge import down_incidents
from starpulse.bridge.requests import metrics_of as bridge_metrics_of
from starpulse.event_log import incident_requests, latest, served_tools, start_requests
from starpulse.event_log.bucket import Bucket
from starpulse.event_log.child_cpu import metrics_of as child_cpu_metrics_of
from starpulse.event_log.follower_lag import metrics_of as follower_lag_metrics_of
from starpulse.event_log.outbox_metrics import depth as outbox_depth
from starpulse.event_log.readmodel.adopt_latest import adopt_stored
from starpulse.event_log.store.policy_registry import PolicyRegistry
from starpulse.event_log.stream import Unavailable
from starpulse.event_log.wake import StopEvent
from starpulse.harness.adapters.outbound.harness_settings import HarnessSettings
from starpulse.intake.catalog import CATALOG
from starpulse.intake.configured import Adapters
from starpulse.machine_engine.model.transitions import Table
from starpulse.pulls.adapters.inbound.delivery import Projected, refresh_on_save
from starpulse.pulls.adapters.outbound.card_prs import restater
from starpulse.runs.adapters.inbound.cloudevents import CloudEventsIngest
from starpulse.runs.adapters.inbound.grafana_notice import notice_webhook
from starpulse.runs.application.queries import projection as runs_projection
from starpulse.runs.model import opt_in
from starpulse.scheduler.adapters.exposition import autopilot_exposition, incident_hold_exposition
from starpulse.scheduler.adapters.remote import Remote
from starpulse.sessions import identity
from starpulse.sessions.states import SessionStates
from starpulse.views.adapters.inbound import documented_reads, tracing
from starpulse.views.adapters.inbound.asgi_app import page_app
from starpulse.views.adapters.inbound.page_server import DRAIN_S, PageServer
from starpulse.views.adapters.inbound.snapshots import Snapshots
from starpulse.views.adapters.outbound import (
    board_flow,
    open_task_series,
    request_durations,
    slice_outliers,
    worker_metrics,
    write_durations,
)
from starpulse.views.adapters.outbound.gc_pauses import PAUSES, bound_full_collections
from starpulse.views.adapters.outbound.process_metrics import process_gauges
from starpulse.views.adapters.outbound.signal_folds import SignalFolds
from starpulse.views.adapters.outbound.storage_metrics import (
    SCRAPE_CACHE_S,
    Held,
    docs_exposition,
    storage_exposition,
)
from starpulse.views.application.commands import geometry, guard
from starpulse.views.application.queries.jobs_read import read_job_names
from starpulse.views.bin.blocks import ApiConfig
from starpulse.views.ports.services import Services
lazy from starpulse.bridge.board_changes import BoardChanges
lazy from starpulse.cli import board_tools
lazy from starpulse.cli.lane_mcp import mcp_app, served_fingerprint
lazy from starpulse.event_log.event_log import EventLog, bound_wal, warm_in_append
lazy from starpulse.event_log.machine_store import MachineStore
lazy from starpulse.event_log.migrate import StoreNotMigrated
lazy from starpulse.event_log.opening import database_url
lazy from starpulse.event_log.readmodel.read_model import ReadModel
lazy from starpulse.event_log.store.machine_registry import BOARD_ACTIVATIONS
lazy from starpulse.pulls.adapters.outbound.pulls import PullStore
lazy from starpulse.sessions.adapters.outbound.restarts import HarnessRestarts

logger = logging.getLogger(__name__)


@dataclasses.dataclass(frozen=True)
class Host:
    """What the page needs from `starpulse.runtime`, the composition root that builds it: no context imports `runtime`,
    so `runtime` passes these in. `probes` is the live health probes, `contract` the doctor's reading of them, `readiness`
    the reader of `/api/health` over the log, the feed and the config, `documents` each declared machine document by
    name."""

    config: Callable[..., ApiConfig]
    resolve_listen: Callable[..., None]
    prepare: Callable[..., tuple[Any, ...]]
    inherited_socket: Callable[[Any], socket.socket | None]
    listen: Callable[..., socket.socket]
    announce: Callable[..., None]
    announce_ready: Callable[[Any], None]
    assemble: Callable[..., tuple[Any, Any]]
    documents: Callable[..., dict[str, Mapping[str, Any]]]
    history_store: Callable[..., Any]
    contract: Callable[..., Any]
    readiness: Callable[..., Callable[[], dict[str, Any]]]
    buckets: Callable[[Any], tuple[Bucket, Bucket]]
    intake_metrics: Callable[..., Callable[[], str]]
    probes: Any
    static: Path
    listen_fd_env: str
    discover: Callable[[Path | None], Path | None]  # the config file in use, linked ones resolved
    forge_machines: Mapping[str, dict[str, Any]]  # the forge adapter's described machines, by name
    attach: Callable[[Any, Any], None] = lambda log, config: None  # gives the log its events stream
    #: starts publishing the `serve.ready` event once the readiness report holds (`runtime.serve_events`)
    serve_ready: Callable[..., Any] = lambda report, port, board, stop: None
    #: the event set once the child this one replaces has ended, None where it replaces none (`runtime.hold.go_event`)
    predecessor_gone: Callable[[MutableMapping[str, str]], threading.Event | None] = lambda environ: None


def check_views(machines: Mapping[str, Mapping[str, Any]]) -> None:
    """Raise `ValueError` naming each View the Board file declares that reads what the OpenAPI document lacks or shows a
    machine or lane the board lacks: the server does not start on it."""
    if views := machines["board"].get("views"):
        try:
            declared_views.check(
                views, documented_reads.reads(), machines, [s["id"] for s in machines["board"]["states"]]
            )
        except ValueError as exc:
            raise ValueError(f"board.yaml views: {exc}") from exc


def adopt_stored_rows(log: EventLog) -> None:
    """Move the harness rows an older release left in `machine_tasks` into the `latest` bucket; a bucket that cannot take them now
    leaves them stored, and the next start moves them."""
    try:
        if moved := adopt_stored(log.engine):
            logger.info("moved %d harness rows to the latest bucket", moved)
    except Unavailable:
        logger.warning("the latest bucket is unreachable: the stored harness rows stay", exc_info=True)


def worker_series(config: ApiConfig) -> Callable[[], str]:
    """What the `serve` processes counted into the shared files, but the families this process renders itself. A worker
    that serves its own `/metrics` counts nothing there, and no gauge there is then current: one a worker of an earlier
    release left would otherwise be served beside its replacement's."""
    return worker_metrics.metrics_of(
        worker_metrics.families(process_gauges(), request_durations.exposition(), write_durations.exposition()),
        gauges=config.contexts_metrics_address is None,
    )


def _tell_listen_child(
    gone: threading.Event | None,
    listen_port: int,
    base: str,
    served: Callable[[str], None],
    document: Callable[[], Mapping[str, Any]],
) -> None:
    """Record the tools this child serves and tell `mcp-listen` of them, once no older child answers the shared socket:
    a session told sooner could list the old tools again."""
    if gone is not None:
        gone.wait()
    current = served_fingerprint(document(), board_tools.tools(base, os.environ))
    served(current)
    served_tools.tell(listen_port, current)


def main(argv: list[str] | None, parser: argparse.ArgumentParser, *, host: Host) -> None:
    args = parser.parse_args(argv)
    config = host.config(parser, args.config)
    host.resolve_listen(args, config)
    ready = host.prepare(parser, args, config)
    try:
        listening = host.inherited_socket(os.environ)
    except ValueError as exc:
        parser.exit(1, f"{exc}\n")
    os.environ.pop(host.listen_fd_env, None)
    serve_page(parser, args, config, ready, listening or host.listen(parser, args), host=host)


def serve_page(
    parser: argparse.ArgumentParser,
    args: argparse.Namespace,
    config: ApiConfig,
    ready: tuple[Any, ...],
    listening: socket.socket,
    *,
    host: Host,
) -> None:
    """Build the Page API and serve it on `listening` until stopped: in the `starpulse worker api` child."""
    tracing.configure(os.environ)
    guard.writers = config.writers
    producer_tokens, opted_in = ready
    path = host.discover(args.config)
    base = path.parent if path else Path.cwd()
    board_dir = base / str(config.board.get("path", DEFAULT_PATH))
    port = listening.getsockname()[1]
    # Every reader keeps its own cursor over the one event log, so a second copy on another port sees every entry too.
    url = database_url(config.database_url, base)
    try:
        log = EventLog(url)
        host.attach(log, config)
        adopt_stored_rows(log)
        # the page is drawn from the Task read model each write saves, so no task file is read here
        model = ReadModel(log.engine)
        board, feed = host.assemble(config, base, board_keeps(DisplaySettings(log)), model)
        check_views(feed.machines)
    except (StoreNotMigrated, ValueError) as exc:
        parser.exit(os.EX_CONFIG, f"{exc}\n")  # `serve` stops on this status at the child's first run
    # the history dates the lanes the board adapter replays, so it is open before the adapter starts
    store = host.history_store(config, base, feed.machines)
    feed.record_lanes(store, log)
    rows_held = latest.warm(log.engine)  # every harness row: seconds, beside the rest of the start
    # `starpulse migrate` and `machines import` saved these levels; only a machine file or config edited since, with neither
    # run, leaves one to work out here, at the change itself
    drawn = (feed.machines, feed.roles.wire(), feed.phase_machine)
    if not geometry.hold(log.engine, *drawn):
        logger.warning("the store lacks the Star Map geometry of its machines: working it out")
        threading.Thread(
            target=partial(geometry.save, log.engine, *drawn, serving=True), name="geometry", daemon=True
        ).start()
    stop = StopEvent()
    bound_wal(log.engine, stop, store.engine)  # this thread checkpoints, so no request's COMMIT here does
    board.attach(log, drawn=feed.machines)
    ready_lane = config.scheduler.eligible_lane(Table(feed.machines["board"]).initial)
    feed.ready.set()
    # what the workers keep in the key-value buckets is applied as each change is pushed, so no request waits for it
    state, saved = host.buckets(config)
    pulls = PullStore(log.engine)
    feed.on_relinked(
        lambda task: restater(feed.changes, model, pulls, feed.cited, feed.delivered)([task])
    )  # a link moves the pull requests its row holds
    saved.watch(refresh_on_save(pulls), stop)  # the first change set holds every save the store's load may have missed
    # `starpulse worker pulls` runs the context, as a child of this process or beside it; this process reads its
    # projection and asks it
    pulled = Projected(state, feed)
    pulled.restore()  # what the bucket holds now is drawn before the first request; the watch keeps it current
    pulled.follow(stop)
    # the analytics routes read the per-session folds of the signal table; the `signal-folds` context of
    # `starpulse worker contexts` keeps them current, so no fold runs in this process
    signal_folds = SignalFolds(
        log,
        state,
        feed.titled,
        phase_machine=feed.phase_machine,
        counted_once_since=config.analytics.counted_once_since,
    )
    signal_folds.follow(stop)
    # `starpulse worker runs` runs the run adapters and the pushed-runs follower; this process
    # draws the workflows that worker keeps in the bucket, and starts a run only when the page asks; an opt-in
    # worker's instance also shows the page whether that worker's process runs
    watched = {name: opt_in.Liveness(state, name) for name in opted_in}
    runs = runs_projection.Projected(state, feed, watched)
    runs.restore()
    runs.follow(stop)  # an opt-in worker that exits announces nothing, so its liveness is followed too
    warm_in_append()  # the first push of a notice or event would otherwise load the config and open the history inside its request
    host.announce(port)

    cloudevents = (
        CloudEventsIngest(
            {p.name: p for p in config.producers},
            producer_tokens,
            log,
            {**feed.machines, **host.forge_machines},
        )
        if producer_tokens
        else None
    )

    def never_done(task: str) -> bool:
        return feed.placement(task)[2] is None  # an archived one is finished

    def board_flow_text() -> str:
        cards = feed.scheduled_tasks()
        ids = [card["id"] for card in cards]
        paths = store.lane_paths(ids)
        return (
            board_flow.open_tasks_exposition(cards, feed.roles, never_done)
            + open_task_series.exposition(cards, feed.roles, never_done, time.time(), paths, store.sessions(ids))
            + open_task_series.park_sources(cards, feed.roles, paths)
            + open_task_series.open_asks(cards, feed.roles)
        )

    kept_harnesses = HarnessSettings(log, config.harnesses) if config.harnesses else None
    scheduler = (
        Remote(log, state, kept_harnesses.can_start, kept_harnesses.declared.as_toml())
        if kept_harnesses
        else Remote(log, state)
    )
    scheduler.follow(stop)  # `GET /api/admin` and the scheduler reads answer from the status this keeps
    services = Services(
        machines=MachineStore(log.engine),
        forge_machines=host.forge_machines,
        policy_registry=PolicyRegistry(log.engine),
        adapters=Adapters(log.engine, CATALOG),
        harnesses=config.harnesses,
        harness_settings=kept_harnesses,
        harness=config.harness,
        sessions=SessionStates(log.engine, config.session_harnesses()).rows,
        ask_start=partial(start_requests.ask, state) if config.start_sessions and config.task_actor else None,
        dispatch=dispatcher(
            log, config.session_harness().local_id, partial(identity.harness_of, default=config.harness)
        ),
        tell_holder=teller(log, feed),
        open_incident=partial(incident_requests.request, state) if config.task_actor else None,
        incident_requires=config.bridge.incident_requires,
        entrypoint=config.session_harness().entrypoint,
        live=identity.current().live,
        restarts=HarnessRestarts(config.session_harness(), config.bridge.resume) if config.start_sessions else None,
        ask_restart=partial(start_requests.ask_restart, state) if config.start_sessions and config.task_actor else None,
        restart_asked=partial(start_requests.restart_asked, state) if config.task_actor else None,
        restart_checkpoint=partial(start_requests.keep_checkpoint, state) if config.task_actor else None,
        events=cloudevents,
        scheduler=scheduler,
        display=DisplaySettings(log),
        faro_url=config.faro_url,
        contract=lambda: host.contract(read_job_names(feed), config, host.probes),
        ready=host.readiness(log, feed, config),
        pulls=pulls,
        telemetry=signal_folds,
        analytics=config.analytics,
        webhook=notice_webhook(cloudevents, config.webhook_producer, os.environ[config.webhook_token_env or ""])
        if config.webhook_producer and cloudevents
        else None,
        documents=project_machines.Watched(
            lambda: host.documents(config, base),
            base,
            base / str(config.board["machine"]) if "machine" in config.board else None,
        ),
        scrape_cache_s=SCRAPE_CACHE_S,
        worker_metrics=worker_series(config),
        alert_owner_metrics=lambda: alert_owner_exposition(
            feed.scheduled_tasks(),
            config.alert_owner_prefix,
            feed.roles.done,
            time.time(),
            feed.roles.final,
            feed.closed_referrers,
        ),
        flow_aggregate_metrics=flow_aggregates_metrics_of(state),
        autopilot_metrics=lambda: autopilot_exposition(log, state) + incident_hold_exposition(feed, ready_lane),
        storage_metrics=Held(
            lambda: (
                storage_exposition(
                    database=Path(sqlite_file) if (sqlite_file := make_url(url).database) else None,
                    board=board_dir,
                )
                + docs_exposition(board_dir, log.engine)
            )
        ),
        # the bridge runs in `starpulse worker contexts` and reads its consumers' lag; each scrape asks it
        bridge_metrics=bridge_metrics_of(f"nats://127.0.0.1:{config.bridge.port}", config.bridge.board),
        follower_lag_metrics=follower_lag_metrics_of(
            log, state, others={down_incidents.CONSUMER: lambda: down_incidents.lag_of(log, config.bridge.board)}
        ),
        board_flow_metrics=board_flow_text,
        slice_outlier_metrics=lambda: slice_outliers.exposition(
            state, config.analytics.size_goal_wte, config.analytics.outlier_ratio, time.time()
        ),
        child_cpu_metrics=child_cpu_metrics_of(state),
        outbox_metrics=lambda: outbox_depth(log),
        intake_metrics=Held(host.intake_metrics(config), SCRAPE_CACHE_S),
    )
    changes = BoardChanges(f"nats://127.0.0.1:{config.bridge.port}", config.bridge.board)
    snapshots = Snapshots(changes)
    gc.callbacks.append(PAUSES.callback)
    bound_full_collections()
    # a deploy reinstalls the venv under this process, so it serves a copy of the build it started with
    build = tempfile.TemporaryDirectory(prefix="starpulse-page-")
    static = Path(shutil.copytree(host.static, build.name, dirs_exist_ok=True))
    # temp cleanup would age out the files nobody has read; it skips a directory someone holds a lock on
    locked = os.open(static, os.O_RDONLY)
    fcntl.flock(locked, fcntl.LOCK_SH)
    served = served_tools.noted(state)
    listen_port = config.bridge.mcp_listen_port

    def document() -> dict[str, Any]:
        """The served OpenAPI document, which the agent sessions' tools are built from."""
        return json.loads(app.fastapi.rendered().body)

    recovered = partial(served_tools.retell, listen_port) if listen_port else lambda current: None
    mcp = mcp_app(document, served, recovered, partial(log.signal_version, BOARD_ACTIVATIONS))
    app = page_app(feed, snapshots, static, store, board, services, mcp=mcp)
    gone = host.predecessor_gone(os.environ)  # consumed either way, so no command step inherits it
    if listen_port:
        base_url = f"http://127.0.0.1:{port}"
        threading.Thread(
            target=_tell_listen_child,
            args=(gone, listen_port, base_url, served, document),
            name="tools-told",
            daemon=True,
        ).start()

    def stopping() -> None:
        changes.stopping()  # on a full stop the NATS server stops with this process: no read waits out its timeout
        snapshots.announce("restarting", {"at": time.time()})

    def serving() -> None:
        host.announce_ready(os.environ)
        fresh = host.readiness(log, feed, config, restarted=True)  # `/api/health` stays ready through a reload
        host.serve_ready(fresh, config.bridge.port, config.bridge.board, stop)

    rows_held.join()  # so the Star Map's first rows read waits for no load
    try:
        app.prime()
    except Exception:
        logger.warning(
            "the Star Map's opening reads were not answered ahead: its first viewer's are slower", exc_info=True
        )
    try:
        httpd = PageServer(
            app,
            (args.host, args.port),
            listening,
            tls=config.tls,
            stopping=stopping,
            drain_s=DRAIN_S,
            serving=serving,
        )
        httpd.run()
    finally:
        stop.set()
        log.close()
        store.engine.dispose()
        os.close(locked)
        build.cleanup()
