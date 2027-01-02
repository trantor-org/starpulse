"""Serve StarPulse: every lifecycle machine, the tasks in each, and the workflows of each runs adapter instance.

    .venv/bin/python -m starpulse.runtime.serving.server [--host 127.0.0.1] [--port 8766] [--config .starpulse/starpulse.toml]

Every endpoint, its payload and its refusals are in `docs/endpoints/`, one file per route group.
"""

import argparse
import logging
import os
import signal
import socket
import sys
import threading
from _thread import interrupt_main
from pathlib import Path

from starpulse.contracts.requests import agent_key
from starpulse.event_log.database.location import agent_secret_path, database_url, sqlite_file, writer_socket_path
from starpulse.runtime.collaborators import wiring
from starpulse.runtime.config.loading import Config, discover
from starpulse.runtime.github_listen import listener as github_listen
from starpulse.runtime.mcp_listen import listener as mcp_listen
from starpulse.runtime.nats_server.server import CHILD, bridge_commands, runs_on
from starpulse.runtime.nats_server.server import listening as nats_listening
from starpulse.runtime.remote_listen import listener as remote_listen
from starpulse.runtime.serving import events as serve_events
from starpulse.runtime.serving.listen import (
    held_socket,
    inherited_socket,
    listen,
    listen_options,
    resolve_listen,
    writer_socket,
)
from starpulse.runtime.supervising.control import state_file
from starpulse.runtime.supervising.hold import (
    BOOT_ENV,
    CONTEXTS_METRICS_FD_ENV,
    GITHUB_FD_ENV,
    GITHUB_LISTEN_FD_ENV,
    LISTEN_FD_ENV,
    REMOTE_MCP_FD_ENV,
    RESTARTED_ENV,
    WRITER_FD_ENV,
    WRITER_PROGRAM,
    adopted_from_env,
    boot_token,
)
from starpulse.runtime.supervising.supervisor import Supervisor, worker_commands
lazy from starpulse.runtime.collaborators import buckets
lazy from starpulse.runtime.serving.readiness import forget_starts, record_exit


def serve_parser() -> argparse.ArgumentParser:
    """The `starpulse serve` command line."""
    parser = argparse.ArgumentParser(prog="starpulse serve", description=__doc__.splitlines()[0] if __doc__ else None)
    listen_options(parser)
    parser.add_argument(
        "--config", type=Path, help="the TOML config file; default .starpulse/starpulse.toml when it exists"
    )
    return parser


def stay_until_stopped() -> None:
    """Block until Ctrl-C or `SIGTERM`: `serve` has no page of its own while a child serves it.

    The wait is a read of the signal wakeup pipe, not an `Event`: the kernel may hand a signal to the supervisor's thread,
    which cannot interrupt a wait in the main thread but does write the pipe."""
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    woken, wake = os.pipe()
    os.set_blocking(wake, False)
    signal.set_wakeup_fd(wake)
    try:
        while True:
            os.read(woken, 4096)
    except KeyboardInterrupt:
        pass
    finally:
        signal.set_wakeup_fd(-1)
        os.close(woken)
        os.close(wake)


def forget_old_starts(config: Config) -> None:
    """Drop the context stamps of the image this one re-executed from; a bucket it cannot reach is logged, and the page
    then reads the old image's contexts as started until the new ones stamp again."""

    try:
        forget_starts(buckets.state(config), os.environ[BOOT_ENV])
    except Exception:
        logging.getLogger(__name__).warning("serve: cannot drop the old image's context stamps", exc_info=True)


def main(argv: list[str] | None = None) -> None:
    logging.basicConfig(level=logging.INFO)  # the forge's cost of each pull request read is an INFO line
    parser = serve_parser()
    args = parser.parse_args(argv)
    config = wiring.read_config(parser, args.config)
    if not config.start_stored_adapters:
        logging.getLogger(__name__).info(
            "serve: start_stored_adapters is false: no stored adapter is started and none of their ports is bound"
        )
    wiring.export_github_token(config)
    resolve_listen(args, config)
    try:
        listening = inherited_socket(os.environ)
    except ValueError as exc:
        parser.exit(1, f"{exc}\n")
    os.environ.pop(
        LISTEN_FD_ENV, None
    )  # the workers started below are handed what they hold, not what this process was
    adopted = adopted_from_env(os.environ)  # the children the previous image handed over: the Page API, the contexts
    port = config.bridge.port
    if CHILD not in adopted and nats_listening(
        port
    ):  # a child would connect to it and keep its pid in that server's `state`
        parser.exit(os.EX_CONFIG, f"serve: port {port} is taken: another NATS server holds the [bridge] port\n")
    # one token per start, which each context stamps once it has started; a re-exec that adopts a child keeps the one
    # that child checks, and drops the stamps of the contexts the old image started unless it keeps the contexts child,
    # whose stamps are still true
    os.environ[BOOT_ENV] = boot_token(os.environ, adopted)
    os.environ[RESTARTED_ENV] = serve_events.restarted(os.environ, adopted)
    path = discover(args.config)
    if adopted and "contexts" not in adopted:
        forget_old_starts(config)
    wiring.prepare(parser, args, config)
    commands = {
        **worker_commands(args.config),
        **bridge_commands(config, path),
    }
    if "api" in commands:  # bound once the config is accepted and before the board, the history or a worker starts
        listening = listening or listen(parser, args)
    # the pulls child is handed the intake receiver's socket, which outlives it: a delivery or export posted while it is
    # replaced waits in the backlog
    held: dict[str, dict[str, socket.socket]] = {}
    address = config.receiver_address if "pulls" in commands else None
    if kept := held_socket(os.environ, GITHUB_FD_ENV, address, "intake receiver"):
        held["pulls"] = {GITHUB_FD_ENV: kept}
    # and the `github-listen` child its own, so a delivery posted while that one is replaced waits too
    github, listen_on = config.github, config.bridge.github_listen_port
    address = (github.host, listen_on) if github and listen_on else None
    if kept := held_socket(os.environ, GITHUB_LISTEN_FD_ENV, address, "github listener"):
        held[github_listen.CHILD] = {GITHUB_LISTEN_FD_ENV: kept}
    # and the `contexts` child the one it serves its `/metrics` on, so a scrape made while it is replaced waits
    address = config.contexts_metrics_address if "contexts" in commands else None
    if kept := held_socket(os.environ, CONTEXTS_METRICS_FD_ENV, address, "contexts metrics"):
        held["contexts"] = {CONTEXTS_METRICS_FD_ENV: kept}
    # the writer's socket is held here too, so a write sent while the writer is replaced waits in its backlog
    store = database_url(config.database_url, path.parent if path else Path.cwd())
    writer_path = writer_socket_path(sqlite_file(store))
    # every child inherits the secret's name: a launch mints a session's key with it, and the API checks one
    agent_key.keep_secret(agent_secret_path(sqlite_file(store)))
    writes = writer_socket(os.environ, WRITER_FD_ENV, writer_path)
    writer_path = Path(writes.getsockname())  # its own path while another `serve` of this store holds the store's
    held["writer"] = {WRITER_FD_ENV: writes}
    os.environ.pop(WRITER_FD_ENV, None)
    refused: list[str] = []

    def refuse(name: str) -> None:
        refused.append(name)
        interrupt_main()  # wakes `stay_until_stopped`, which stops the other children

    state = buckets.state(config)

    def record(worker: str, code: int | None) -> None:
        try:
            record_exit(state, os.environ[BOOT_ENV], worker, code)
        finally:
            if code is not None:  # a bucket the crash left unreachable must not hide it from a waiting deploy
                serve_events.announce_crash(config.bridge.port, config.bridge.board, worker, code)

    # what a reload leaves running while it is unchanged: a restart of the NATS server kept every replacement waiting on
    # JetStream's restore, and replacing `mcp-listen` drops its open streams, the only ones the restart check can see
    keeps = {CHILD: runs_on(commands[CHILD])}
    if listen_port := config.bridge.mcp_listen_port:
        commands[mcp_listen.CHILD] = child = mcp_listen.command(listen_port)
        keeps[mcp_listen.CHILD] = mcp_listen.runs_on(child)
    # its socket is held here too, so a cloud call made while it is replaced waits; its tools are the Page API's
    address = None
    if (remote_port := config.bridge.remote_mcp_port) and "api" in commands and listening:
        if os.environ.get(remote_listen.TOKEN_ENV):
            child = remote_listen.command(remote_port, listening.getsockname(), config.tls)
            commands[remote_listen.CHILD] = child
            keeps[remote_listen.CHILD] = remote_listen.runs_on(child, config.tls)
            address = ("127.0.0.1", remote_port)
            # a child handed no socket bound the port itself, as under a release that held none: it is ended, since the
            # port can be bound here only once it is gone
            if REMOTE_MCP_FD_ENV not in os.environ and (own := adopted.pop(remote_listen.CHILD, None)):
                own.end()
        else:
            logging.getLogger(__name__).warning(
                "serve: the remote MCP listener is not started: %s is unset", remote_listen.TOKEN_ENV
            )
    if kept := held_socket(os.environ, REMOTE_MCP_FD_ENV, address, "remote MCP listener"):
        held[remote_listen.CHILD] = {REMOTE_MCP_FD_ENV: kept}
    if github and listen_on:
        commands[github_listen.CHILD] = child = github_listen.command(args.config)
        keeps[github_listen.CHILD] = github_listen.runs_on(child, listen_on, github, config.bridge.port)
    supervisor = Supervisor(
        commands,
        sockets={"api": listening} if "api" in commands else {},
        held=held,
        standby={"contexts", "pulls"},
        keeps=keeps,
        # none reads the store: `mcp-listen` holds the streams the restart check sees, and GitHub waits 10 s for the listener
        holds_through={CHILD, mcp_listen.CHILD, github_listen.CHILD, remote_listen.CHILD},
        warm=180.0,  # the ceiling for the contexts worker (the pulls worker is quicker), which prepares in a few seconds beside the old one
        control=state_file(store),
        limits=config.worker_memory,
        adopted=adopted or None,
        refuse=refuse,
        on_exit=record,
        tells={"writer": WRITER_PROGRAM},
    )
    supervisor.start()
    # after the start: on a full restart the NATS server is up only now, and no process writes these two maps
    threading.Thread(target=buckets.purge_old_copies, args=(config,), name="old-copy-purge", daemon=True).start()
    try:
        stay_until_stopped()
    finally:
        supervisor.stop()
        writer_path.unlink(missing_ok=True)  # no writer now holds the store: a later caller writes it itself
    if refused:  # the child printed the reason on the stderr it shares with this process
        why = (
            "NATS is required and its server did not start"
            if refused[0] == CHILD
            else f"the {refused[0]} worker refused the config"
        )
        parser.exit(1, f"serve: {why}\n")


if __name__ == "__main__":
    main()
