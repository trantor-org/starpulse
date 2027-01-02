"""`starpulse worker <context>`: one bounded context as its own process, beside `serve`; and `starpulse api`, the API.

`writer` makes the store's writes and is a program of its own (`runtime.workers.writer_exec`); `pulls` is the Pulls context (the pull request store's projection from the machine events and its manual refresh, the task actor and the release of
dependents); `scheduler` is the Scheduler context, run by `starpulse.scheduler.bin.scheduler_worker`; `runs` is the
Runs context, run by `starpulse.runs.bin.runs_worker`; `github-actions`, `systemd`, `temporal` and `woodpecker` are the run Adapters, each run by `serve`'s `contexts` child for the `[[runs]]` instances that name it, run by
`starpulse.runs.bin.adapter_worker`; `board` is the Board context's writer (the Start Criteria dating), run by `starpulse.board.bin.board_worker`;
`contexts` runs every one of those as threads of this one process (`starpulse.runtime.workers.contexts`).

`pulls` is run by `starpulse.pulls.bin.pulls_worker`, and the API by `starpulse.views.bin.api_server` on the socket
`serve` hands it. This module is the composition root of these processes: it builds the collaborators one needs
(`runtime.collaborators.assembly`, `runtime.supervising.hold`, `runtime.collaborators.wiring`) and hands them to its `main`, as no context imports `runtime`.
Each writes a machine event's history in the transaction that appends it (`assembly.write_history_with_events`).
"""

import argparse
import gc
import logging
import os
from collections.abc import Callable, MutableMapping
from functools import partial
from pathlib import Path
from typing import Any

from starpulse.event_log.database.location import project_folder
from starpulse.event_log.log.event_log import use_pool_role
from starpulse.event_log.wakes.wake import StopEvent
from starpulse.event_log.writer import client
from starpulse.runtime.config.file import linked_folder
from starpulse.runtime.serving.listen import listen_options
from starpulse.runtime.supervising.memory import watch
lazy from starpulse.board.adapters.holder_idle import dispatcher, teller
lazy from starpulse.board.adapters.kept_views import board_keeps
lazy from starpulse.board.adapters.milestone_machine import MILESTONE_MACHINES
lazy from starpulse.harness.adapters.outbound.harness_settings import HarnessSettings
lazy from starpulse.history.application.queries import stays
lazy from starpulse.pulls.adapters.outbound.card_prs import restater
lazy from starpulse.pulls.adapters.outbound.pulls import StoredPulls
lazy from starpulse.runs.adapters.inbound.cloudevents import CloudEventsIngest
lazy from starpulse.runs.adapters.inbound.grafana_notice import notice_webhook
lazy from starpulse.runs.adapters.inbound.log_ingest import LogIngest
lazy from starpulse.runs.adapters.inbound.temporal_completion import completion
lazy from starpulse.runs.application.queries import stored_jobs
lazy from starpulse.runtime.collaborators import buckets, event_stream
lazy from starpulse.runtime.serving import events as serve_events
lazy from starpulse.runtime.serving.readiness import readiness
lazy from starpulse.runtime.sessions.cursor_spend import binds as cursor_spend
lazy from starpulse.runtime.sessions.mail import collectors
lazy from starpulse.runtime.sessions.opening import harness_move, opens_new_work
lazy from starpulse.runtime.sessions.reopen import reaching_machine, running_unlisted, session_harness
lazy from starpulse.runtime.supervising.hold import BOOT_ENV, CONTEXTS_METRICS_FD_ENV, RESTARTED_ENV
lazy from starpulse.runtime.workers import metrics_listen
lazy from starpulse.runtime.workers.contexts import contexts_of
lazy from starpulse.scheduler.adapters.remote import Remote
lazy from starpulse.sessions.adapters.outbound.detected_models import DetectedModels
lazy from starpulse.sessions.adapters.outbound.probe import LocalProbe
lazy from starpulse.sessions.adapters.outbound.restarts import HarnessRestarts
lazy from starpulse.views.adapters.inbound import tracing

logger = logging.getLogger(__name__)

#: The run Adapters that run as their own workers (`starpulse.runs.bin.adapter_worker`): `serve`'s `contexts` child runs one as a thread for each that a `[[runs]]` instance names.
OPT_IN = ("github-actions", "systemd", "woodpecker")
CONTEXTS = (
    "writer",
    "pulls",
    "scheduler",
    "runs",
    "board",
    *OPT_IN,
    "contexts",
)


def worker_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="starpulse worker", description="Run one bounded context of StarPulse as its own process."
    )
    parser.add_argument(
        "context",
        choices=CONTEXTS,
        help="the bounded context to run",
    )
    return _options(parser)


def api_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="starpulse api", description="Run StarPulse's API as its own process.")
    parser.set_defaults(context="api")
    return _options(parser)


def _options(parser: argparse.ArgumentParser) -> argparse.ArgumentParser:
    parser.add_argument(
        "--config",
        type=Path,
        default=None,
        help="the config `serve` runs from; default: .starpulse/starpulse.toml in the working directory, else the defaults",
    )
    listen_options(parser)  # read by the API: where the page listens when `serve` hands it no socket
    return parser


def _readiness(log: Any, feed: Any, config: Any, restarted: bool = False) -> Callable[[], dict[str, Any]]:
    """The reader of `/api/v1/health` over the contexts `config` makes `serve` supervise and the boot token it handed them;
    with `restarted`, of `serve.ready`, which counts only the contexts this restart started."""

    restart = os.environ.get(RESTARTED_ENV) if restarted else None
    contexts = [*contexts_of(config), "pulls"]
    return readiness(log, buckets.state(config), feed, contexts, os.environ.get(BOOT_ENV), restart)


def api(argv: list[str]) -> None:
    """`starpulse api`: the API, on the socket `serve` hands it."""
    main(argv, api_parser())


def main(argv: list[str] | None = None, parser: argparse.ArgumentParser | None = None) -> None:
    """Run the process `argv` names. Each bin is imported only for its own context: the other processes' closures hold no
    page, scheduler or run adapter module."""
    logging.basicConfig(level=logging.INFO)
    parser = parser or worker_parser()
    args = parser.parse_args(argv)
    if args.context == "writer":
        from starpulse.runtime.workers import writer_exec

        writer_exec.run(args.config)
    client.route_to_writer()  # every other process sends its writes to the writer of a store `serve` holds a socket for
    use_pool_role(args.context)
    watch(args.context)
    from starpulse.runtime.collaborators.assembly import (
        history_store,
        own_pull_merged,
        scheduler_board,
        worker_board,
        write_history_with_events,
    )

    write_history_with_events(args.config)
    if args.context == "api":
        gc.disable()  # what a boot allocates lives on, so collecting while it does only costs 0.5 s of a reload
        from starpulse.cli.ops import doctor
        from starpulse.github.adapters.outbound.github import GITHUB_MACHINES
        from starpulse.runtime.collaborators import wiring
        from starpulse.runtime.collaborators.assembly import assemble, documents, follow_board
        from starpulse.runtime.config.loading import discover
        from starpulse.runtime.serving import listen, sched
        from starpulse.runtime.sessions import capacity
        from starpulse.runtime.supervising.hold import LISTEN_FD_ENV, announce_ready, go_event
        from starpulse.views.bin import api_server

        def serving(environ: MutableMapping[str, str]) -> None:
            gc.freeze()  # what the boot loaded lives as long as the process: no collection walks it again
            gc.enable()
            announce_ready(environ)

        sched.shorten_slice()  # before the page-server and request-worker threads start, which inherit it
        host = api_server.Host(
            config=wiring.read_config,
            resolve_listen=listen.resolve_listen,
            prepare=wiring.prepare,
            inherited_socket=listen.inherited_socket,
            listen=listen.listen,
            announce=wiring.announce,
            announce_ready=serving,
            assemble=assemble,
            follow_board=follow_board,
            documents=documents,
            history_store=history_store,
            contract=doctor.contract,
            readiness=_readiness,
            state_bucket=buckets.state,
            account_seams=capacity.account_seams,
            detected_models=DetectedModels,
            inbox_registration=capacity.inbox_registration,
            harness_move=harness_move,
            reaching_machine=reaching_machine,
            running_unlisted=running_unlisted,
            session_harness=session_harness,
            collectors=collectors,
            stored_pulls=StoredPulls,
            restater=restater,
            run_events=CloudEventsIngest,
            temporal_completion=completion,
            jobs=stored_jobs,
            stays=stays,
            cursor_spend=cursor_spend,
            board_keeps=board_keeps,
            notice_webhook=notice_webhook,
            kept_harnesses=HarnessSettings,
            scheduler=Remote,
            dispatcher=dispatcher,
            teller=teller,
            restarts=HarnessRestarts,
            attach=event_stream.attach,
            serve_ready=serve_events.announce_ready,
            probes=doctor.LIVE,
            static=wiring.STATIC,
            forge_machines=GITHUB_MACHINES,
            milestone_machines=MILESTONE_MACHINES,
            discover=discover,
            listen_fd_env=LISTEN_FD_ENV,
            predecessor_gone=go_event,
        )
        try:
            api_server.main(argv, parser, host=host)
        finally:
            gc.enable()  # a page that stopped before it served
        # A reload waits for this process to exit, and interpreter shutdown would first collect its whole served heap (1.4
        # to 2.1 s): everything is closed by now, so freeze it out of that collection.
        gc.freeze()
        return None
    tracing.configure(os.environ)  # the herdr commands a worker runs; the API sets its own up as it serves
    from starpulse.runtime.config.loading import discover, load
    from starpulse.runtime.supervising.hold import BOOT_ENV, hold

    # each context's bin reads its section of the root config, which only the runtime loads
    loader = {"discover": discover, "load": load}

    if args.context == "contexts":
        from starpulse.runtime.supervising.hold import announce_ready, go_event
        from starpulse.runtime.workers.contexts import contexts_of, run_contexts

        path = discover(args.config)
        try:
            config = load(path)
            names = contexts_of(config)
            stop, go = StopEvent(), go_event(os.environ)
            address = config.contexts_metrics_address
            answering = address and metrics_listen.start(address, stop, CONTEXTS_METRICS_FD_ENV, go)
            run_contexts(
                config, path, names, stop, child=args.context,
                go=go, prepared=lambda: announce_ready(os.environ),
            )  # fmt: skip
            if answering:
                answering.join()  # a scrape accepted before the stop gets its answer
        except (OSError, ValueError) as exc:
            parser.exit(1, f"{path}: {exc}\n")
        # A reload waits for this process to exit, and interpreter shutdown would first collect its whole heap: everything is
        # stopped by now, so freeze it out of that collection.
        gc.freeze()
        return None
    if args.context == "scheduler":
        from starpulse.bridge.subjects.account_room import account_room
        from starpulse.runtime.sessions import reopen as session_reopen
        from starpulse.scheduler.bin import scheduler_worker

        return scheduler_worker.main(
            argv,
            parser,
            **loader,
            worker_board=scheduler_board,
            hold=hold,
            probe=LocalProbe,
            delivered=own_pull_merged,
            rooms=account_room,
            ends=session_reopen.gone_ender,
            opens=opens_new_work,
            reach=session_reopen.scheduler_reach,
            state_bucket=buckets.state,
            attach=event_stream.attach,
        )
    if args.context == "runs":
        from starpulse.runs.bin import runs_worker
        from starpulse.runtime.collaborators.wiring import run_adapters

        return runs_worker.main(
            argv,
            parser,
            **loader,
            run_adapters=run_adapters,
            worker_board=worker_board,
            state_bucket=buckets.state,
            hold=hold,
            attach=event_stream.attach,
        )
    if (
        args.context in OPT_IN
    ):  # a run adapter's worker: the `contexts` child runs it, the runs worker leaves it its instances
        from starpulse.runs.bin import adapter_worker
        from starpulse.runtime.collaborators.wiring import github_actions_transport, run_adapters

        return adapter_worker.main(
            argv,
            parser,
            args.context,
            **loader,
            run_adapters=run_adapters,
            worker_board=worker_board,
            github=github_actions_transport,
            state_bucket=buckets.state,
            hold=hold,
            attach=event_stream.attach,
        )
    if args.context == "board":
        from starpulse.board.bin import board_worker
        from starpulse.runtime.collaborators.assembly import assemble, follow_board
        from starpulse.runtime.collaborators.row_follow import follow
        from starpulse.runtime.workers.writer_followers import feed_followers

        def followers(parser: argparse.ArgumentParser, config: Any) -> Any:
            return feed_followers(buckets.state(config), config.session_harnesses())

        return board_worker.main(
            argv, parser, **loader, assemble=assemble, history_store=history_store, follow=follow,
            follow_board=follow_board, followers=followers, hold=hold, attach=event_stream.attach,
        )  # fmt: skip
    from starpulse.event_log.metrics.child_cpu import keep_process
    from starpulse.github.adapters.inbound.pull.projection import GitHubFields
    from starpulse.github.adapters.outbound.pin_reader import GitHub
    from starpulse.github.adapters.outbound.pull.store import GitHubPulls
    from starpulse.pulls.bin import pulls_worker
    from starpulse.runtime.serving.listen import handed_socket
    from starpulse.runtime.serving.readiness import stamp
    from starpulse.runtime.supervising.hold import GITHUB_FD_ENV, announce_ready, go_event
    from starpulse.runtime.workers import intake_receiver
    from starpulse.runtime.workers.delivery_wiring import start_delivery

    def started(state):
        if boot := os.environ.get(BOOT_ENV):
            stamp(state, "pulls", boot)

    path = discover(args.config)
    return pulls_worker.main(
        argv,
        parser,
        **loader,
        worker_board=worker_board,
        history_store=history_store,
        start_delivery=partial(
            start_delivery,
            base=path.parent if path else Path.cwd(),
            commands_in=project_folder(linked_folder(args.config)),
        ),
        intake_receiver=partial(intake_receiver.start, listening=handed_socket(GITHUB_FD_ENV)),
        intake_check=intake_receiver.check,
        pins_of=GitHub,
        pull_store=GitHubPulls,
        ingest=LogIngest,
        forge_fields=GitHubFields(),
        state_bucket=buckets.state,
        attach=event_stream.attach,
        hold=hold,
        go=go_event(os.environ),
        prepared=lambda: announce_ready(os.environ),
        kept=lambda state: keep_process(state, "pulls"),
        started=started,
    )
