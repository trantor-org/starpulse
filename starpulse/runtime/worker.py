"""`starpulse worker <context>`: one bounded context as its own process, beside `serve`; and `starpulse api`, the API.

`writer` makes the store's writes and is a program of its own (`runtime.writer_exec`); `pulls` is the Pulls context (the pull request store's projection from the machine events and its manual refresh, the task actor and the release of
dependents); `scheduler` is the Scheduler context, run by `starpulse.scheduler.bin.scheduler_worker`; `runs` is the
Runs context, run by `starpulse.runs.bin.runs_worker`; `github-actions`, `systemd`, `temporal` and `woodpecker` are the run Adapters, each run by `serve`'s `contexts` child for the `[[runs]]` instances that name it, run by
`starpulse.runs.bin.adapter_worker`; `board` is the Board context's writer (the Start Criteria dating), run by `starpulse.board.bin.board_worker`;
`contexts` runs every one of those as threads of this one process (`starpulse.runtime.contexts`).

`pulls` is run by `starpulse.pulls.bin.pulls_worker`, and the API by `starpulse.views.bin.api_server` on the socket
`serve` hands it. This module is the composition root of these processes: it builds the collaborators one needs
(`runtime.assembly`, `runtime.hold`, `runtime.wiring`) and hands them to its `main`, as no context imports `runtime`.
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

from starpulse.event_log.event_log import use_pool_role
from starpulse.event_log.wake import StopEvent
from starpulse.event_log.writer import client
from starpulse.runtime.listen import listen_options
from starpulse.runtime.memory import watch
lazy from starpulse.runtime import event_stream, metrics_listen, serve_events
lazy from starpulse.runtime.config import REHEARSE_ENV, rehearsing
lazy from starpulse.runtime.contexts import REHEARSED_CONTEXTS, contexts_of
lazy from starpulse.runtime.hold import BOOT_ENV, CONTEXTS_METRICS_FD_ENV, RESTARTED_ENV
lazy from starpulse.runtime.readiness import readiness
lazy from starpulse.runtime.supervisor import worker_commands

logger = logging.getLogger(__name__)

#: The run Adapters that run as their own workers (`starpulse.runs.bin.adapter_worker`): `serve`'s `contexts` child runs one as a thread for each that a `[[runs]]` instance names.
OPT_IN = ("github-actions", "systemd", "woodpecker")
CONTEXTS = (
    "writer",
    "api",  # `worker api`, the previous release's `serve` command for the API: drop once this release is live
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
        help="the config `serve` runs from; default: starpulse.toml in the working directory, else the defaults",
    )
    listen_options(parser)  # read by the API: where the page listens when `serve` hands it no socket
    return parser


def _readiness(log: Any, feed: Any, config: Any, restarted: bool = False) -> Callable[[], dict[str, Any]]:
    """The reader of `/api/health` over the contexts `config` makes `serve` supervise and the boot token it handed them;
    with `restarted`, of `serve.ready`, which counts only the contexts this restart started."""
    from starpulse.runtime import buckets

    own = [] if rehearsing() else ["pulls"]
    restart = os.environ.get(RESTARTED_ENV) if restarted else None
    contexts = [*contexts_of(config), *own]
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
    # a hand-started worker would reach the live host: `pulls` runs board hooks and reads GitHub
    if rehearsing() and args.context not in {*worker_commands(None), *REHEARSED_CONTEXTS}:
        parser.error(f"a rehearsal does not start the {args.context} worker: unset {REHEARSE_ENV} to run it")
    if args.context == "writer":
        from starpulse.runtime import writer_exec

        writer_exec.run(args.config)
    client.route_to_writer()  # every other process sends its writes to the writer of a store `serve` holds a socket for
    use_pool_role(args.context)
    watch(args.context)
    from starpulse.runtime.assembly import (
        history_store,
        own_pull_merged,
        scheduler_board,
        worker_board,
        write_history_with_events,
    )

    write_history_with_events(args.config)
    if args.context == "api":
        gc.disable()  # what a boot allocates lives on, so collecting while it does only costs 0.5 s of a reload
        from starpulse.cli import doctor
        from starpulse.github.adapters.outbound.github import GITHUB_MACHINES
        from starpulse.runtime import buckets, listen, sched, wiring
        from starpulse.runtime.assembly import assemble, documents, intake_metrics
        from starpulse.runtime.config import discover
        from starpulse.runtime.hold import LISTEN_FD_ENV, announce_ready, go_event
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
            documents=documents,
            history_store=history_store,
            contract=doctor.contract,
            readiness=_readiness,
            buckets=buckets.both,
            attach=event_stream.attach,
            serve_ready=serve_events.announce_ready,
            intake_metrics=intake_metrics,
            probes=doctor.LIVE,
            static=wiring.STATIC,
            forge_machines=GITHUB_MACHINES,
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
    from starpulse.runtime.config import discover, load
    from starpulse.runtime.hold import BOOT_ENV, hold

    # each context's bin reads its section of the root config, which only the runtime loads
    loader = {"discover": discover, "load": load}

    if args.context == "contexts":
        from starpulse.runtime.contexts import contexts_of, run_contexts
        from starpulse.runtime.hold import announce_ready, go_event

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
        # A reload waits for this process to exit, and interpreter shutdown would first collect its whole heap (2 s, over half
        # of it the `latest` rows): everything is stopped by now, so freeze it out of that collection.
        gc.freeze()
        return None
    if args.context == "scheduler":
        from starpulse.bridge.account_room import account_room
        from starpulse.runtime import buckets
        from starpulse.scheduler.bin import scheduler_worker

        return scheduler_worker.main(
            argv,
            parser,
            **loader,
            worker_board=scheduler_board,
            hold=hold,
            delivered=own_pull_merged,
            rooms=account_room,
            state_bucket=buckets.state,
            attach=event_stream.attach,
        )
    if args.context == "runs":
        from starpulse.runs.bin import runs_worker
        from starpulse.runtime import buckets
        from starpulse.runtime.wiring import run_adapters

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
        from starpulse.runtime import buckets
        from starpulse.runtime.wiring import run_adapters

        return adapter_worker.main(
            argv,
            parser,
            args.context,
            **loader,
            run_adapters=run_adapters,
            worker_board=worker_board,
            state_bucket=buckets.state,
            hold=hold,
            attach=event_stream.attach,
        )
    if args.context == "board":
        from starpulse.board.bin import board_worker
        from starpulse.runtime import buckets
        from starpulse.runtime.assembly import assemble
        from starpulse.runtime.row_follow import follow
        from starpulse.runtime.wiring import run_adapters
        from starpulse.runtime.writer_followers import feed_followers

        def followers(parser: argparse.ArgumentParser, config: Any) -> Any:
            return feed_followers(run_adapters(parser, config), buckets.state(config), config.session_harnesses())

        return board_worker.main(
            argv, parser, **loader, assemble=assemble, history_store=history_store, follow=follow,
            followers=followers, hold=hold, attach=event_stream.attach,
        )  # fmt: skip
    from starpulse.event_log.child_cpu import keep_process
    from starpulse.github.adapters.inbound.pull_projection import GitHubFields
    from starpulse.github.adapters.outbound.pin_reader import GitHub
    from starpulse.github.adapters.outbound.pull_store import GitHubPulls
    from starpulse.pulls.bin import pulls_worker
    from starpulse.runtime import buckets
    from starpulse.runtime.delivery_wiring import start_delivery
    from starpulse.runtime.hold import GITHUB_FD_ENV, announce_ready, go_event
    from starpulse.runtime.intake_receiver import start as intake_receiver
    from starpulse.runtime.listen import handed_socket
    from starpulse.runtime.readiness import stamp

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
        start_delivery=partial(start_delivery, base=path.parent if path else Path.cwd()),
        intake_receiver=partial(intake_receiver, listening=handed_socket(GITHUB_FD_ENV)),
        pins_of=GitHub,
        pull_store=GitHubPulls,
        forge_fields=GitHubFields(),
        buckets=buckets.both,
        attach=event_stream.attach,
        hold=hold,
        go=go_event(os.environ),
        prepared=lambda: announce_ready(os.environ),
        kept=lambda state: keep_process(state, "pulls"),
        started=started,
    )
