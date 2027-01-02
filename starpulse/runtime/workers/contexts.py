"""`starpulse worker contexts`: the background contexts as threads of one process over one replica.

Each context (Board, Delivery, Scheduler, Runs, Search and the run Adapters) keeps the `start` its own
`starpulse worker <context>` process runs; here each runs on a thread named `ctx-<name>` over one event log, one board
and one read-model fold, where `serve` today supervises a process for each.

A context whose `start` raises is stopped, waits a growing backoff and starts again on its own thread, while every other
context's thread stays. A context that hangs, or whose loop dies after `start` returned, is not restarted. `SIGTERM`
stops every context; `SIGHUP` reloads each one that started.

This module is part of the composition root (`starpulse.runtime`): it imports each bin lazily, as no context imports
`runtime`.
"""

import argparse
import logging
import math
import os
import sys
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any

from starpulse.board.model.adapter_types import ADAPTER_CONTEXTS
from starpulse.event_log.database.opening import database_url
from starpulse.event_log.log.event_log import EventLog
from starpulse.event_log.metrics import child_cpu, series
from starpulse.event_log.state import served_tools
from starpulse.event_log.wakes.wake import StopEvent
from starpulse.runtime.config.loading import Config
from starpulse.runtime.serving.readiness import stamp
from starpulse.runtime.supervising.hold import BOOT_ENV
lazy from starpulse.event_log.asks import prompted
lazy from starpulse.event_log.asks.usage_limits import stopped_among
lazy from starpulse.event_log.database.location import project_folder
lazy from starpulse.event_log.store.workspaces import WorkspaceRecords
lazy from starpulse.harness.adapters.inbound.telemetry import exported_telemetry
lazy from starpulse.history.application.queries import stays
lazy from starpulse.runtime.collaborators import buckets
lazy from starpulse.runtime.collaborators.wiring import github_actions_transport
lazy from starpulse.runtime.sessions import reopen as session_reopen
lazy from starpulse.runtime.sessions import reports
lazy from starpulse.runtime.sessions.inboxless import Inboxless
lazy from starpulse.runtime.sessions.opening import opens_new_work
lazy from starpulse.runtime.workers import board_figures
lazy from starpulse.sessions.adapters.outbound.probe import LocalProbe
lazy from starpulse.sessions.identity import halted
lazy from starpulse.sessions.ports.harness import without_inbox
lazy from starpulse.sessions.ports.notify import Line

if TYPE_CHECKING:
    from starpulse.history.adapters.outbound.session_ledger import SessionLedger

logger = logging.getLogger(__name__)

#: Starts one context on the stop event it is given and returns its reload.
Starter = Callable[[threading.Event], Callable[[], None]]

#: The first and the longest wait, in seconds, before a context whose start raised starts again; each wait doubles.
BACKOFF_S = (1.0, 30.0)

_JOIN_S = 5.0

#: How long a thread keeps the interpreter before another may take it, in seconds. The default 5 ms made a thread that
#: calls SQLite many times per event wait that long for each call behind a CPU-bound context: 305 events/s alone
#: fell to 4 with two such threads. At 0.1 ms the commit-to-ack time of an event beside three CPU-bound threads fell from
#: 26 to 16 ms at the median and 45-50 to 30 ms at p95 (0.5 ms before), for about 12% of what eight such threads compute.
SWITCH_INTERVAL_S = 0.0001


#: The context that starts first: the others wait for its first start, so a replaced process folds the Board before
#: anything else competes for it (the Board Writer Folds Through a Deploy: a writer down is a page stale).
LEADER = "board"
SECOND = "scheduler"  # starts Ready work, so it starts right after the leader, alone

#: The contexts that always run here, in start order; the run Adapters follow them (`adapter_contexts`).
BACKGROUND_CONTEXTS = (
    "scheduler",
    "runs",
    "signal-folds",
    "flow-aggregates",
    "board",
)


def contexts_of(config: Config) -> list[str]:
    """The contexts this process runs for `config`: `BACKGROUND_CONTEXTS`, Search only with an `embeddings_url`, then the
    run Adapters its `[[runs]]` instances name, then the bridge, what sessions report and, with the `claude_code` adapter enabled, the fold of its exports."""
    from starpulse.runtime.supervising.supervisor import adapter_contexts

    kept = list(BACKGROUND_CONTEXTS)
    folds = ["claude-code"] if config.claude_code else []
    return [*kept, *adapter_contexts(config), "bridge", "session-reports", *folds]


class _Refusing(argparse.ArgumentParser):
    """The parser `run_adapters` reports a bad runs instance to: it raises where a worker's parser would exit."""

    def exit(self, status: int = 0, message: str | None = None) -> Any:
        raise ValueError((message or "").strip())


class _SharedBoard:
    """The one board and feed of the process: the Board context's when it runs here, otherwise built on first use."""

    def __init__(self, names: Sequence[str], build: Callable[[], tuple[Any, Any]], stop: StopEvent) -> None:
        self._owned = "board" in names
        self._build = build
        self._stop = stop
        self._lock = threading.Lock()
        self._ready = threading.Event()
        self._built: tuple[Any, Any] | None = None

    def publish(self, board: Any, feed: Any) -> None:
        self._built = (board, feed)
        self._ready.set()

    def peek(self) -> tuple[Any, Any] | None:
        """The board and feed when the Board context has published them, else None; never waits."""
        return self._built

    def get(self) -> tuple[Any, Any]:
        """The board and feed, waiting for the Board context to publish them; raises when the process stops first."""
        if not self._owned:
            with self._lock:
                if self._built is None:
                    self.publish(*self._build())
        self._stop.listen(self._ready.set)
        try:
            if not self._stop.is_set():  # a stop set before `listen` calls nothing
                self._ready.wait()
        finally:
            self._stop.unlisten(self._ready.set)
        if self._built is None:
            raise RuntimeError("stopped before the board was built")
        return self._built

    def __call__(self, *_args: object, **_kwargs: object) -> tuple[Any, Any]:
        return self.get()


class _SharedStore:
    """The one history store of the process, built by the first context that asks, as `serve` shares its one: a store
    for each context is a database engine, its pool and page caches for each."""

    def __init__(self, build: Callable[..., Any]) -> None:
        self._build = build
        self._lock = threading.Lock()
        self._store: Any = None

    def __call__(self, config: Config, base: Path, machines: Mapping[str, dict]) -> Any:
        with self._lock:
            if self._store is None:
                self._store = self._build(config, base, machines)
            return self._store


def default_starters(
    config: Config,
    path: Path | None,
    base: Path,
    log: EventLog,
    names: Sequence[str],
    stop: StopEvent,
    go: threading.Event | None = None,
) -> dict[str, Starter]:
    """The starter of each context in `names`, all over `log` and one board; with `go`, the Board writer starts as a standby
    that takes over the writer role when `go` is set. Raises `ValueError` for a name that is no
    context or a `[[runs]]` instance whose adapter the config cannot load."""
    from starpulse.runtime.collaborators.assembly import (
        assemble,
        follow_board,
        own_pull_merged,
        worker_board,
    )
    from starpulse.runtime.collaborators.assembly import history_store as build_history_store
    from starpulse.runtime.collaborators.row_follow import follow
    from starpulse.runtime.config.loading import load

    history_store = _SharedStore(build_history_store)
    shared = _SharedBoard(names, lambda: worker_board(config, base, log, stop), stop)
    adapters: Sequence[Any] = []
    if "runs" in names or any(name in names for name in ADAPTER_CONTEXTS):
        from starpulse.runtime.collaborators.wiring import run_adapters

        adapters = run_adapters(_Refusing(), config)
    if config.contexts_metrics_address:
        series.draw("board", board_figures.figures(config, base, log, shared.peek, history_store))

    def board(own: threading.Event) -> Callable[[], None]:
        from starpulse.board.bin import board_worker
        from starpulse.bridge.publishing.board_changes import BoardChanges
        from starpulse.runtime.workers.writer_followers import feed_followers

        return board_worker.start(
            config, path, base, log, own, load=load, assemble=assemble, history_store=history_store, follow=follow,
            follow_board=follow_board, ready=shared.publish,
            followers=feed_followers(buckets.state(config), config.session_harnesses(), config.accounts),
            snapshots=BoardChanges(f"nats://127.0.0.1:{config.bridge.port}", config.bridge.board), go=go,
        )  # fmt: skip

    def scheduler(own: threading.Event) -> Callable[[], None]:
        from starpulse.bridge.subjects.account_room import account_room
        from starpulse.runtime.collaborators.assembly import scheduler_board
        from starpulse.runtime.sessions import reopen as session_reopen
        from starpulse.scheduler.bin import scheduler_worker

        return scheduler_worker.start(
            config, path, base, log, own, load=load, probe=LocalProbe,
            worker_board=lambda *_: scheduler_board(config, base, log, own),
            delivered=own_pull_merged, rooms=account_room, ends=session_reopen.gone_ender, opens=opens_new_work,
            reach=session_reopen.scheduler_reach, state=buckets.state(config),
        )  # fmt: skip

    def runs(own: threading.Event) -> Callable[[], None]:
        from starpulse.runs.bin import runs_worker

        return runs_worker.start(
            config, path, base, log, own, load=load, adapters=adapters, worker_board=shared,
            state=buckets.state(config),
        )  # fmt: skip

    def adapter(name: str) -> Starter:
        def start(own: threading.Event) -> Callable[[], None]:
            from starpulse.runs.bin import adapter_worker
            from starpulse.runs.model import opt_in

            return adapter_worker.start(
                config, path, base, log, own, load=load, worker_board=shared, github=github_actions_transport,
                adapters=opt_in.followed_by(adapters, name), state=buckets.state(config),
            )  # fmt: skip

        return start

    def session_ledger() -> SessionLedger:
        from starpulse.history.adapters.outbound.session_ledger import SessionLedger
        from starpulse.views.adapters.outbound.signal_folds import counting

        return SessionLedger(
            log,
            buckets.ledgers(config),
            buckets.state(config),
            counting(lambda tasks: shared()[1].titled(tasks)),
            reviewers=config.analytics.reviewers,
        )  # the board's feed starts at the first fold

    def signal_folds(own: StopEvent) -> Callable[[], None]:
        # what these followers count is served by this process's own `/metrics`, so their sums stay off the API's GIL
        from starpulse.history.model.spend import PEER_HOURS
        from starpulse.views.adapters.outbound.board_flow import BoardFlow
        from starpulse.views.adapters.outbound.signal_folds import SignalFolds, SpendNorm
        from starpulse.views.adapters.outbound.slice_metrics import SliceMetrics

        _, feed = shared()
        store, settled = history_store(config, base, feed.machines), (feed.roles.review, feed.roles.done)
        state = buckets.state(config)
        folds = SignalFolds(
            log,
            stays,
            feed.titled,
            phase_machine=feed.phase_machine,
            counted_once_since=config.analytics.counted_once_since,
        )
        slices = SliceMetrics(
            log,
            store,
            feed.titled,
            settled,
            weigh=lambda task, at: folds.weigh(task, time.time() - PEER_HOURS * 3600, before=at),
            goals=dict(config.analytics.size_goal_wte),
        )
        feed.on_swapped(lambda: slices.settle_in((feed.roles.review, feed.roles.done)))
        flow = BoardFlow(log, store, feed.titled, feed.roles)
        threading.Thread(target=flow.follow, args=(own,), name="board-flow", daemon=True).start()
        # a settle is weighed once, so none before the start's pass has brought the stored norms to this release's weights
        counted = threading.Thread(target=slices.follow, args=(own,), name="slice-metrics", daemon=True)
        norm = SpendNorm(log, stays, state, feed.phase_machine, on_first_pass=counted.start, folds=folds)
        threading.Thread(target=norm.follow, args=(own,), name="spend-norm", daemon=True).start()
        return lambda: logger.info("signal-folds: the analytics config is read at start; restart to apply a change")

    def flow_aggregates(own: threading.Event) -> Callable[[], None]:
        # what this follower counts is served by this process's own `/metrics`, so its counting stays off the API's GIL
        from starpulse.board.adapters import flow_aggregates as flows
        from starpulse.harness.model.harness import SESSION_MACHINES
        from starpulse.history.model.liveness import work_machines

        board, feed = shared()
        store = history_store(config, base, feed.machines)
        flows.start(
            feed,
            board,
            log,
            buckets.state(config),
            own,
            store.lane_path,
            work=lambda: work_machines(feed.machines, flows.BOARD, feed.roles.working),
            sessions=SESSION_MACHINES,
            phase_time=store.phase_time,
            finish_time=store.finish_time,
            delivery_progress=store.delivery_progress,
            start_time=store.start_time,
            task_labels=store.task_labels,
        )
        return lambda: logger.info("flow-aggregates: the board config is read at start; restart to apply a change")

    def bridge(own: StopEvent) -> Callable[[], None]:
        from starpulse.bridge.following import inbox
        from starpulse.bridge.publishing import worker
        from starpulse.event_log.sessions import tasks as session_tasks
        from starpulse.pulls.adapters.outbound.pulls import stored_head
        from starpulse.runtime.sessions.delivery import (
            TaskReads,
            bound_task,
            checked_on_events,
            continuation_of,
            end_watcher,
            forget_ended,
            handing,
            held_task,
            only_waiting,
            route,
            running,
            successor_of,
        )
        from starpulse.sessions.adapters.outbound.account_routes import AccountStates
        from starpulse.sessions.adapters.outbound.wake_metrics import Wakes

        reads = TaskReads(lambda: built[1] if (built := shared.peek()) else None)
        lane_of = reads.lane_of

        def held_by(session: str) -> str | None:
            built = shared.peek()
            return None if built is None else held_task(built[1], session)

        harness = config.session_harness()
        state = buckets.state(config)
        wakes = Wakes(state, lane_of)

        heard = served_tools.heard(config.bridge.mcp_listen_port, state)
        refresh = harness.refresh_with(
            lambda: served_tools.since(state),
            held_by,
            session_reopen.stale_restart(config, state, lambda: built[1] if (built := shared.peek()) else None),
            heard,
        )
        task_of = bound_task(log.engine, harness)
        adapters = session_reopen.account_routes(config)
        routes = session_reopen.session_reach(config, adapters, log, harness.name, lambda: shared()[1])
        registry = inbox.registry_in(base, config.bridge.sessions_dir)
        reach = session_reopen.finding_machine(config, log.engine, harness, partial(inbox.config_dir, registry))
        notifier = harness.notifier(
            wakes,
            refresh,
            reopen=session_reopen.reopener(config, harness, log, base, lambda: shared()[1]),
            routes=routes,
            agent=session_reopen.session_model(config, harness.name, log, lambda: shared()[1]),
            reach=reach,
        )

        def folder(task: str) -> str:
            built = shared.peek()
            uuid = built[1].uuid_of(task) if built else None
            made = WorkspaceRecords(log.engine).read(uuid) if uuid else None
            return made["folder"] if made and made["removedOn"] is None else str(project_folder(base))

        def told_by_reopening(name: str) -> Inboxless:
            mute = harnesses[name]
            mute_routes = session_reopen.session_reach(config, adapters, log, name, lambda: shared()[1])
            return Inboxless(
                log.engine,
                mute,
                mute_routes,
                state,
                mute.notifier(
                    lambda _session, _lines: None,  # counted once the session reports the start
                    routes=mute_routes,
                    agent=session_reopen.session_model(config, name, log, lambda: shared()[1]),
                ),
                held_by,
                folder,
                reads.keeps_lines,
                reach=session_reopen.reaching_machine(config, log.engine, name),
            ).awaiting_reports(state)

        harnesses = config.session_harnesses()
        inboxless = [told_by_reopening(name) for name in without_inbox(harnesses)]
        prompted.follow_had(
            lambda session, rows: wakes(session, [Line(*row) for row in rows]), state, own
        )  # the lines a task actor's start or a reopened chat has
        check_ends, unwatched = end_watcher(
            log,
            registry,
            harness,
            without_inbox(harnesses),
            partial(adapters.opened, log.engine),
            held_by,
            session_ledger(),
            own,
            reach,
            state,
        )
        watch_ends = checked_on_events(own, check_ends, unwatched)
        if adapters.adapters:  # a wait an account's route dropped is opened again as that account comes back
            AccountStates(state).follow(partial(watch_ends, math.inf), own)
        events = None
        if config.producers:
            from starpulse.github.adapters.outbound.github import GITHUB_MACHINES
            from starpulse.runs.adapters.inbound.cloudevents import CloudEventsIngest
            from starpulse.runs.adapters.inbound.ingest import tokens as ingest_tokens
            from starpulse.runtime.collaborators.assembly import declared

            machines = declared(config, base)[1]
            events = CloudEventsIngest(
                {p.name: p for p in config.producers},
                ingest_tokens(config.producers, os.environ),
                log,
                {**machines, **GITHUB_MACHINES},
            )
        return worker.start(
            config.bridge.port,
            config.bridge.board,
            config.bridge.subscriptions,
            log,
            lambda: shared()[1],
            own,
            route(
                registry,
                notifier,
                harness,
                config.bridge.quiet_moves,
                lambda repo, number: stored_head(log.engine, repo, number),
                lane_of,
                reads.open_pull,
                lambda: shared()[1].roles,
                reads.closed,
                frozen=reads.frozen,
                state=state,
                waking=partial(session_tasks.waking_session, log.engine, state, harness.name),
                waiting=only_waiting(lambda: built[1] if (built := shared.peek()) else None),
                quiet_checks=config.bridge.quiet_checks,
                # with no task actor to start it, a task session is resumed here like any other
                hand_over=handing(state, lambda: built[1] if (built := shared.peek()) else None)
                if config.task_actor and config.start_sessions
                else None,
                continuation=continuation_of(lambda: built[1] if (built := shared.peek()) else None),
                routes=routes,
                successor=successor_of(lambda: built[1] if (built := shared.peek()) else None, task_of),
                task_of=task_of,
                inboxless=inboxless,
                row_id=partial(session_tasks.row_id, log.engine),
                standing=reads.standing,
                reach=reach,
            ),
            forget_ended(registry, harness, routes, reach),
            watch_ends,
            events,
            running(harness, routes, reach),
            lambda name: shared.peek() is None or held_by(name) is not None,
            task_of,
            state=state,
            halted=lambda names: (
                set().union(*(each.busy(names) for each in inboxless))
                | (halted(built[1], names) if (built := shared.peek()) else set())
                # only the actor answers a stop, so with none a held line would wait for ever
                | (stopped_among(state, set(names)) if config.task_actor and config.start_sessions else set())
            ),
        )

    def claude_code(own: threading.Event) -> Callable[[], None]:
        from starpulse.intake.telemetry.otel import fold

        if (settings := config.claude_code) is None:
            raise ValueError("the claude-code context needs the claude_code adapter enabled")
        fold(config, log, own, exported_telemetry(settings, config.analytics, session_ledger()))
        return lambda: None  # nothing to re-read: enabling the adapter is a restart block

    def session_reports(own: StopEvent) -> Callable[[], None]:
        reports.start(config, log, own, session_ledger)
        return lambda: None  # nothing to re-read

    known: dict[str, Starter] = {
        "board": board, "scheduler": scheduler, "runs": runs,
        "signal-folds": signal_folds, "flow-aggregates": flow_aggregates, "bridge": bridge, "claude-code": claude_code,
        "session-reports": session_reports,
        **{name: adapter(name) for name in ADAPTER_CONTEXTS},
    }  # fmt: skip
    unknown = [name for name in names if name not in known]
    if unknown:
        raise ValueError(f"no such context: {', '.join(unknown)}")
    return {name: known[name] for name in names}


def _keep(
    name: str,
    starter: Starter,
    stop: StopEvent,
    reloads: dict[str, Callable[[], None]],
    stops: dict[str, threading.Event],
    backoff: tuple[float, float],
    started: Callable[[str], None] | None = None,
    *,
    ahead: Sequence[threading.Event] = (),
    gate: threading.Event | None = None,
    go: threading.Event | None = None,
    prepared: Callable[[], None] | None = None,
) -> None:
    """Start the context on its own stop event, again after a growing wait each time `starter` raises, then hold the
    thread until the process stops. A failed start's stop event is set, so what it began before raising ends. `started`
    is told the name once `starter` returns; a failure of its own is logged, never a failed start.

    A context waits for every event of `ahead` before its first start, and sets its own `gate` once that attempt has
    returned or raised: `run_contexts` gives the `LEADER`, then the `SECOND`, a `gate` the contexts after it wait on, so
    neither start is one of several competing for the process.

    A standby process (`go`) is a replacement preparing beside the process it replaces: the leader's start is its
    prepare, `prepared` is told once it returns, and every other context waits for `go` before its first start. The
    leader's stop event is set by `run_contexts` after every other context ended, so the Board stays the last to go."""
    leads = name == LEADER
    for event in ahead:
        event.wait()
    if go is not None and not leads:
        go.wait()
    wait = backoff[0]
    while not stop.is_set():
        own = StopEvent()
        stops[name] = own
        try:
            reloads[name] = starter(own)
        except Exception:
            logger.exception("%s: start failed; starting again in %.1f s", name, wait)
            own.set()
            if gate is not None:
                gate.set()
            # adr-exempt: retry
            if stop.wait(wait):
                return
            wait = min(wait * 2, backoff[1])
            continue
        logger.info("%s: started", name)
        if gate is not None:
            gate.set()
        if leads and prepared:
            prepared()
        if started:
            try:
                started(name)
            except Exception:
                logger.exception("%s: could not record its start", name)
        stop.wait()
        if not leads:
            own.set()
        return


def run_contexts(
    config: Config,
    path: Path | None,
    names: Sequence[str],
    stop: StopEvent,
    *,
    base: Path | None = None,
    starters: Mapping[str, Starter] | None = None,
    hold: Callable[[threading.Event, Callable[[], None]], None] | None = None,
    backoff: tuple[float, float] = BACKOFF_S,
    started: Callable[[str], None] | None = None,
    go: threading.Event | None = None,
    prepared: Callable[[], None] | None = None,
    child: str = "contexts",
) -> None:
    """Run each context of `names` on a `ctx-<name>` thread until `stop` is set, and return once they are told to end.

    `starters` replaces the real starters (tests); `started` is told each context's name as it starts, and without it a
    `serve` boot token (`hold.BOOT_ENV`) makes each start stamp the event log; `hold` is the wait for `SIGTERM` and `SIGHUP` (`runtime.supervising.hold`); `child` names this process for the CPU metric. With `go`, the process is a standby replacement: only the
    leader starts until `go` is set, and `prepared` is told when the leader's start returns.
    Raises `ValueError` before any thread starts when a name is no context or a runs adapter cannot load."""
    sys.setswitchinterval(SWITCH_INTERVAL_S)
    base = base or (path.parent if path else Path.cwd())
    if starters is None:
        from starpulse.runtime.collaborators import event_stream

        log = EventLog(database_url(config.database_url, base))
        event_stream.attach(log, config)
        state = buckets.state(config)
        child_cpu.keep_process(state, child)
        log.keep_wakes(child)
        starters = default_starters(config, path, base, log, names, stop, go)
        boot = os.environ.get(BOOT_ENV)
        if started is None and boot:

            def started(name: str) -> None:
                stamp(state, name, boot)

    if hold is None:
        from starpulse.runtime.supervising.hold import hold
    reloads: dict[str, Callable[[], None]] = {}
    stops: dict[str, threading.Event] = {}
    order = [name for name in (LEADER, SECOND) if name in names]  # each starts before the contexts after it
    gates = {name: threading.Event() for name in order}
    threads = [
        threading.Thread(
            target=_keep,
            args=(name, starters[name], stop, reloads, stops, backoff, started),
            kwargs={
                "ahead": [gates[first] for first in (order[: order.index(name)] if name in gates else order)],
                "gate": gates.get(name),
                "go": go,
                "prepared": prepared,
            },
            name=f"ctx-{name}",
            daemon=True,
        )
        for name in names
    ]
    for thread in threads:
        thread.start()
    if prepared and LEADER not in names:  # no Board writer to prepare: the process is as ready as it will be
        prepared()

    def reload_all() -> None:
        for name, reload in list(reloads.items()):
            try:
                reload()
            except Exception:
                logger.exception("%s: reload failed", name)

    try:
        hold(stop, reload_all)
    finally:
        stop.set()
        for gate in gates.values():
            gate.set()
        if go is not None:
            if not go.is_set() and LEADER in stops:
                stops[
                    LEADER
                ].set()  # never released: its writer sees the stop when `go` wakes it, and takes nothing over
            go.set()  # a context still waiting to start sees the stop
        for name, own in list(stops.items()):
            if name != LEADER:
                own.set()
        for thread in threads:
            if thread.name != f"ctx-{LEADER}":
                thread.join(_JOIN_S)
        if LEADER in stops:  # the Board writer stores that it stopped last, so its stream is stale for the least time
            stops[LEADER].set()
        for thread in threads:
            thread.join(_JOIN_S)
