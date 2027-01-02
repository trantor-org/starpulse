"""`starpulse api`: the API as its own process, a child `serve` supervises.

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
from collections import ChainMap
from collections.abc import Callable, Mapping, MutableMapping
from functools import partial
from pathlib import Path
from typing import Any

from starpulse.board.model import declared_views
from starpulse.board.model.feed.keep import Keep
from starpulse.contracts.requests.writer import CLOUD_TOKEN_ENV
from starpulse.contracts.sessions.harness import Harness
from starpulse.event_log.asks import incident_requests, link_events, start_intents, start_requests, usage_limits
from starpulse.event_log.log import events as machine_events
from starpulse.event_log.metrics import child_cpu
from starpulse.event_log.sessions import switched, typed_prompts
from starpulse.event_log.sessions import tasks as session_tasks
from starpulse.event_log.sessions.activity import Activity
from starpulse.event_log.sessions.helpers import Helpers
from starpulse.event_log.sessions.planned_stops import PlannedStops
from starpulse.event_log.sessions.tool_calls import ToolCalls
from starpulse.event_log.sessions.unreached import Unreached
from starpulse.event_log.state import declared, served_tools
from starpulse.event_log.state.bucket import Bucket
from starpulse.event_log.state.display_settings import DisplaySettings
from starpulse.event_log.state.validation_profile import kept_profile
from starpulse.event_log.store.policy_registry import PolicyRegistry
from starpulse.event_log.wakes.wake import StopEvent
from starpulse.harness.model.harnesses import Harnesses
from starpulse.harness.ports.kept_harnesses import KeptHarnesses
from starpulse.history.ports.task_spend import SpentStays
from starpulse.intake.declaration.catalog import CATALOG
from starpulse.intake.declaration.configured import Adapters
from starpulse.intake.telemetry import session
from starpulse.pulls.ports.stored_pulls import CitedPulls
from starpulse.runs.ports.intake import EventIntake
from starpulse.runs.ports.jobs import StoredJobs
from starpulse.scheduler.ports.controls import SchedulerControls
from starpulse.sessions import identity
from starpulse.sessions.ports.accounts import AccountDirectory, SessionRoutes
from starpulse.sessions.ports.harness import Detected, Reach, SessionRestarts, without_inbox
from starpulse.sessions.ports.notify import Registration
from starpulse.sessions.states import SessionStates
from starpulse.views.adapters.inbound import documented_reads, tracing
from starpulse.views.adapters.inbound.asgi_app import page_app
from starpulse.views.adapters.inbound.page_server import DRAIN_S, PageServer
from starpulse.views.adapters.inbound.snapshots import Snapshots
from starpulse.views.adapters.outbound.gc_pauses import PAUSES, bound_full_collections
from starpulse.views.adapters.outbound.signal_folds import SignalFolds
from starpulse.views.adapters.outbound.storage_metrics import SCRAPE_CACHE_S
from starpulse.views.application.commands import geometry, guard
from starpulse.views.application.queries.jobs_read import read_job_names
from starpulse.views.bin.blocks import ApiConfig
from starpulse.views.ports.services import Collected, Services
lazy from starpulse.agent_tools.board import board_tools
lazy from starpulse.agent_tools.serving.mcp_server import mcp_app, served_fingerprint
lazy from starpulse.bridge.following import inbox
lazy from starpulse.bridge.publishing.board_changes import BoardChanges
lazy from starpulse.event_log.database.migrate import StoreNotMigrated
lazy from starpulse.event_log.database.opening import database_url
lazy from starpulse.event_log.log.event_log import EventLog, bound_wal, warm_in_append
lazy from starpulse.event_log.machines.machine_store import MachineStore
lazy from starpulse.event_log.readmodel.read_model import ReadModel
lazy from starpulse.event_log.store.machine_registry import BOARD_ACTIVATIONS

logger = logging.getLogger(__name__)


@dataclasses.dataclass(frozen=True)
class Host:
    """What the page needs from `starpulse.runtime`, the composition root that builds it: no context imports `runtime`,
    so `runtime` passes these in. `probes` is the live health probes, `contract` the doctor's reading of them, `readiness`
    the reader of `/api/v1/health` over the log, the feed and the config, `documents` each declared machine document by
    name."""

    config: Callable[..., ApiConfig]
    resolve_listen: Callable[..., None]
    prepare: Callable[..., dict[str, str]]  # the producer tokens, once the config and environment can serve
    inherited_socket: Callable[[Any], socket.socket | None]
    listen: Callable[..., socket.socket]
    announce: Callable[..., None]
    announce_ready: Callable[[Any], None]
    assemble: Callable[..., tuple[Any, Any]]
    follow_board: Callable[..., None]  # swaps the assembled board and feed to each activated Board machine version
    documents: Callable[..., dict[str, Mapping[str, Any]]]
    history_store: Callable[..., Any]
    contract: Callable[..., Any]
    readiness: Callable[..., Callable[[], dict[str, Any]]]
    state_bucket: Callable[[Any], Bucket]
    #: the accounts `/api/v1/accounts` answers and the routes that reach them, over the config, the log and the feed
    #: (`runtime.sessions.capacity`)
    account_seams: Callable[[Any, Any, Any], tuple[AccountDirectory, SessionRoutes]]
    #: each harness's models as its program lists them, over the session harnesses, the accounts and those routes
    #: (`sessions.adapters.outbound.detected_models`)
    detected_models: Callable[..., Callable[[str], Detected | None]]
    #: what a session's posted inbox does, over the config, the base folder, those routes, the call that keeps the inbox
    #: and the call that reports the session (`runtime.sessions.capacity`)
    inbox_registration: Callable[..., Callable[[Registration], None]]
    #: whether a start of `(task, harness)` moves the task off its running session, over the config, the log, those
    #: routes, the state and the feed (`runtime.sessions.opening`)
    harness_move: Callable[..., str | None]
    #: what finds the account's machine a session's files are read on, over the config, the store, the harnesses and the
    #: settings folder it registered from (`runtime.sessions.reopen`)
    reaching_machine: Callable[..., Reach]
    #: whether a session of a harness that lists none runs, and a session's harness, each over the config and the store
    #: (`runtime.sessions.reopen`)
    running_unlisted: Callable[..., Callable[[str], bool | None]]
    session_harness: Callable[..., Callable[[str], str]]
    probes: Any
    static: Path
    listen_fd_env: str
    discover: Callable[[Path | None], Path | None]  # the config file in use, linked ones resolved
    forge_machines: Mapping[str, dict[str, Any]]  # the forge adapter's described machines, by name
    milestone_machines: Mapping[str, dict[str, Any]]  # the milestone's described machine, by name
    #: collects a session's waiting messages, and the text of what waits for one in its turn (`runtime.sessions.mail`)
    collectors: Callable[..., tuple[Callable[[str], Collected], Callable[[str], tuple[str, Callable[[], None]]]]]
    #: the adapters of the contexts the page draws, each built here over the log once it is open
    stored_pulls: Callable[[Any], CitedPulls]
    restater: Callable[..., Callable[[list[str]], object]]  # restates the pull requests a task's row holds
    run_events: Callable[..., EventIntake]
    temporal_completion: Callable[..., tuple[int, dict[str, Any]]]  # answers one callback, over the `run_events` intake
    jobs: StoredJobs
    stays: SpentStays
    #: binds `(engine, state)` to the hook's Cursor spend writes
    cursor_spend: Callable[..., tuple[Callable[..., None], Callable[[str], None]]]
    board_keeps: Callable[[DisplaySettings], Callable[[], tuple[Keep, ...]]]
    notice_webhook: Callable[..., Callable[[str | None, bytes], tuple[int, dict]]]
    kept_harnesses: Callable[[Any, Harnesses], KeptHarnesses]
    scheduler: Callable[..., SchedulerControls]
    dispatcher: Callable[..., Callable[..., bool]]
    teller: Callable[..., Callable[[str, str], None]]
    restarts: Callable[[Any], SessionRestarts]
    attach: Callable[[Any, Any], None] = lambda log, config: None  # gives the log its events stream
    #: starts publishing the `serve.ready` event once the readiness report holds (`runtime.serving.events`)
    serve_ready: Callable[..., Any] = lambda report, port, board, stop: None
    #: the event set once the child this one replaces has ended, None where it replaces none (`runtime.supervising.hold.go_event`)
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


def _tell_listen_child(
    gone: threading.Event | None,
    listen_port: int,
    base: str,
    served: Callable[[str], None],
    document: Callable[[], Mapping[str, Any]],
    search_url: str | None,
) -> None:
    """Record the tools this child serves and tell `mcp-listen` of them, once no older child answers the shared socket:
    a session told sooner could list the old tools again."""
    if gone is not None:
        gone.wait()
    current = served_fingerprint(document(), board_tools.tools(base, os.environ, search_url))
    served(current)
    served_tools.tell(listen_port, current)


def main(argv: list[str] | None, parser: argparse.ArgumentParser, *, host: Host) -> None:
    args = parser.parse_args(argv)
    config = host.config(parser, args.config)
    host.resolve_listen(args, config)
    producer_tokens = host.prepare(parser, args, config)
    try:
        listening = host.inherited_socket(os.environ)
    except ValueError as exc:
        parser.exit(1, f"{exc}\n")
    os.environ.pop(host.listen_fd_env, None)
    serve_page(parser, args, config, producer_tokens, listening or host.listen(parser, args), host=host)


def serve_page(
    parser: argparse.ArgumentParser,
    args: argparse.Namespace,
    config: ApiConfig,
    producer_tokens: dict[str, str],
    listening: socket.socket,
    *,
    host: Host,
) -> None:
    """Build the API and serve it on `listening` until stopped: in the `starpulse api` child."""
    cloud_token = os.environ.pop(CLOUD_TOKEN_ENV, "")  # taken, so no process this one starts inherits it
    tracing.configure(os.environ)
    guard.writers = config.writers
    path = host.discover(args.config)
    base = path.parent if path else Path.cwd()
    port = listening.getsockname()[1]
    # Every reader keeps its own cursor over the one event log, so a second copy on another port sees every entry too.
    url = database_url(config.database_url, base)
    try:
        log = EventLog(url)
        host.attach(log, config)
        # the page is drawn from the Task read model each write saves, so no task file is read here
        model = ReadModel(log.engine)
        board, feed = host.assemble(config, base, host.board_keeps(DisplaySettings(log)), model)
        machine_documents = host.documents(config, base)  # held, so no request reads a machine file
        check_views(feed.machines)
    except (StoreNotMigrated, ValueError) as exc:
        parser.exit(os.EX_CONFIG, f"{exc}\n")  # `serve` stops on this status at the child's first run
    # the history dates the lanes the board adapter replays, so it is open before the adapter starts
    store = host.history_store(config, base, feed.machines)
    feed.record_lanes(store, log)
    # `starpulse migrate` and `machines import` saved these levels; only a machine file or config edited since, with neither
    # run, leaves one to work out here, at the change itself
    drawn = (feed.machines, feed.roles.wire(), feed.phase_machine)
    stop = StopEvent()
    drawing = threading.Lock()  # held by each save and by the close of the store, so no save meets a closed one

    def draw(machines: Any, roles: Any, phase: str | None) -> None:
        with drawing:
            if not stop.is_set():
                geometry.save(log.engine, machines, roles, phase, serving=True, stop=stop)

    laying = threading.Thread(target=draw, args=drawn, name="geometry", daemon=True)
    if not geometry.hold(log.engine, *drawn):
        logger.warning("the store lacks the Star Map geometry of its machines: working it out")
        laying.start()
    bound_wal(log.engine, stop, store.engine)  # this thread checkpoints, so no request's COMMIT here does
    board.attach(log)
    feed.on_swapped(lambda: draw(feed.machines, feed.roles.wire(), feed.phase_machine))
    host.follow_board(config, base, board, feed, log, stop)  # after `attach`, which a swap does again
    feed.ready.set()
    state = host.state_bucket(config)
    child_cpu.keep_process(state, "api")
    stops = PlannedStops(state)
    stops.follow(stop)
    unreached = Unreached(state)
    unreached.follow(stop)
    pulls = host.stored_pulls(log.engine)  # read at each request: the pulls worker writes them
    feed.on_relinked(
        lambda task: host.restater(feed.changes, model, pulls, feed.cited, feed.delivered)([task])
    )  # a link moves the pull requests its row holds
    # the analytics routes read the per-session folds of the signal table; the `signal-folds` context of
    # `starpulse worker contexts` keeps them current, so no fold runs in this process
    signal_folds = SignalFolds(
        log,
        host.stays,
        feed.titled,
        phase_machine=feed.phase_machine,
        counted_once_since=config.analytics.counted_once_since,
    )
    warm_in_append()  # the first push of a notice or event would otherwise load the config and open the history inside its request
    host.announce(port)

    cloudevents = (
        host.run_events(
            {p.name: p for p in config.producers},
            producer_tokens,
            log,
            ChainMap(dict(host.forge_machines), feed.machines),  # a view, so a swapped Board machine is the one read
        )
        if producer_tokens
        else None
    )

    kept_harnesses = host.kept_harnesses(log, config.harnesses) if config.harnesses else None
    scheduler = (
        host.scheduler(log, state, kept_harnesses.can_start, kept_harnesses.declared.as_toml())
        if kept_harnesses
        else host.scheduler(log, state)
    )
    answers = link_events.Answers(log, stop)
    # settings and the program name these; each takes a row here, before any request asks its `id`
    account_keys = [(account.harness, account.name) for account in config.accounts]
    declared.keep(log.engine, account_keys, list(Harness), CATALOG)
    accounts, routes = host.account_seams(config, log, feed)
    registrations = inbox.registry_of(path, config.bridge.sessions_dir)
    report_session = session.publisher(f"nats://127.0.0.1:{config.bridge.port}")
    collect_messages, turn_messages = host.collectors(
        config, log.engine, feed, state, lambda task: bool((feed.task(task, lean=True) or {}).get("frozen"))
    )
    record_spend, keep_turn_start = host.cursor_spend(log.engine, state)
    inboxless = without_inbox(config.session_harnesses())
    unlisted = host.running_unlisted(config, log.engine, routes)
    services = Services(
        machines=MachineStore(log.engine),
        shipped_machines={**host.forge_machines, **host.milestone_machines},
        policy_registry=PolicyRegistry(log.engine),
        report_overlaps=config.overlapping_rules == "report",
        adapters=Adapters(log.engine, CATALOG),
        harnesses=config.harnesses,
        harness_settings=kept_harnesses,
        account_names=frozenset(account.name for account in config.accounts),
        detected_models=host.detected_models(config.session_harnesses(), config.accounts, routes),
        harness=config.harness,
        accounts=accounts,
        sessions=SessionStates(log.engine, config.session_harnesses(), stops.all, unreached.reasons).rows,
        keep_usage=partial(usage_limits.keep_usage, state),
        report_session=report_session,
        note_activity=Activity(state).note,
        note_prompt=partial(typed_prompts.submitted, registrations.directory),
        record_spend=record_spend,
        keep_turn_start=keep_turn_start,
        tool_calls=ToolCalls(state),
        helpers=Helpers(
            state,
            config.session_harnesses(),
            host.reaching_machine(config, log.engine, inboxless),
        ),
        collect_messages=collect_messages,
        turn_messages=turn_messages,
        register_inbox=host.inbox_registration(
            config, base, log, routes, partial(inbox.record, path, config.bridge), report_session, unreached
        ),
        ask_start=partial(start_requests.ask, state) if config.start_sessions and config.task_actor else None,
        harness_move=partial(host.harness_move, config, log, routes, state, feed),
        ask_link=answers.ask if config.task_actor else None,
        cite=partial(link_events.cite, log) if config.task_actor else None,
        ask_take=partial(start_intents.ask, answers) if config.task_actor else None,
        ask_switch=partial(start_intents.ask_switch, answers) if config.task_actor else None,
        switched=partial(switched.of, state),
        record_phase=lambda machine, event, task: machine_events.publish(
            machine, event, actor="agent", task=task, log=log
        ),
        record_move=lambda machine, event, actor, task, run, at, event_id: machine_events.publish(
            machine, event, actor=actor, task=task, run=run, now=at, event_id=event_id, log=log
        ),
        dispatch=host.dispatcher(log, config.session_harness().local_id, host.session_harness(config, log.engine)),
        tell_holder=host.teller(log, feed),
        open_incident=partial(incident_requests.request, state) if config.task_actor else None,
        incident_requires=config.bridge.incident_requires,
        entrypoint=partial(inbox.entrypoint, registrations),
        live=identity.live_through(unlisted),
        running=identity.running_through(
            unlisted,
            lambda: [row.runs for row in session_tasks.listed(log.engine, None)],
        ),
        restarts=host.restarts(config.session_harness()) if config.start_sessions else None,
        ask_restart=partial(start_requests.ask_restart, state) if config.start_sessions and config.task_actor else None,
        restart_asked=partial(start_requests.restart_asked, state) if config.task_actor else None,
        ask_profile=partial(start_requests.ask_profile, state) if config.start_sessions and config.task_actor else None,
        temporal_completion=partial(host.temporal_completion, cloudevents) if cloudevents else None,
        jobs=host.jobs,
        scheduler=scheduler,
        display=DisplaySettings(log),
        faro_url=config.faro_url,
        contract=lambda: host.contract(read_job_names(feed, host.jobs), config, host.probes, kept_profile(log.engine)),
        ready=host.readiness(log, feed, config),
        pulls=pulls,
        telemetry=signal_folds,
        analytics=config.analytics,
        webhook=host.notice_webhook(cloudevents, config.webhook_producer, os.environ[config.webhook_token_env or ""])
        if config.webhook_producer and cloudevents
        else None,
        documents=lambda: machine_documents,
        scrape_cache_s=SCRAPE_CACHE_S,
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

    retell = partial(served_tools.retell, listen_port) if listen_port else lambda current: None
    mcp = mcp_app(
        document,
        served,
        retell,
        partial(log.signal_version, BOARD_ACTIVATIONS),
        config.task_search_url,
        lane_in=lambda task: feed.lane_of(task)[1],
        account_of=lambda caller: routes.reaching(log.engine, config.accounts, caller.session, caller.config_dir),
        machine_of=host.reaching_machine(config, log.engine, config_dir=partial(inbox.config_dir, registrations)),
        refused_of=lambda caller: switched.refusal(switched.of(state, caller.session)),
        harness_of=lambda session: session_tasks.harness_bound(log.engine, session),
    )
    app = page_app(feed, snapshots, static, store, board, services, mcp=mcp, stop=stop, cloud_token=cloud_token)
    gone = host.predecessor_gone(os.environ)  # consumed either way, so no command step inherits it
    if listen_port:
        base_url = f"http://127.0.0.1:{port}"
        threading.Thread(
            target=_tell_listen_child,
            args=(gone, listen_port, base_url, served, document, config.task_search_url),
            name="tools-told",
            daemon=True,
        ).start()

    def stopping() -> None:
        changes.stopping()  # on a full stop the NATS server stops with this process: no read waits out its timeout
        snapshots.announce("restarting", {"at": time.time()})

    def serving() -> None:
        host.announce_ready(os.environ)
        fresh = host.readiness(log, feed, config, restarted=True)  # `/api/v1/health` stays ready through a reload
        host.serve_ready(fresh, config.bridge.port, config.bridge.board, stop)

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
        # removed before the wait below: a stop that runs out of grace during it has nothing left on disk to remove
        os.close(locked)
        build.cleanup()
        with drawing:  # waits for the level in progress; `stop` keeps any further one from starting
            log.close()
            store.engine.dispose()
        if laying.is_alive():
            laying.join()
