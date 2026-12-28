"""What the config says opens a session: each account's multiplexer adapter, else the board's own terminal."""

import os
from collections.abc import Callable
from pathlib import Path

from starpulse.board.model.board_feed import BoardFeed
from starpulse.cli.setup.harness_setup import telemetry
from starpulse.event_log.asks import start_requests
from starpulse.event_log.log.event_log import EventLog
from starpulse.event_log.state.bucket import Bucket
from starpulse.runtime import buckets
from starpulse.runtime.config import Config
from starpulse.sessions.adapters.outbound.account_routes import AccountRoutes, AccountStates
from starpulse.sessions.adapters.outbound.account_routes import account_routes as routed
from starpulse.sessions.adapters.outbound.registry import directory
from starpulse.sessions.adapters.outbound.restarts import terminal_reopen
from starpulse.sessions.adapters.outbound.terminal_herdr import HerdrTerminal
from starpulse.sessions.adapters.outbound.terminal_plain import PlainTerminal
from starpulse.sessions.adapters.outbound.terminal_tmux import TmuxTerminal
from starpulse.sessions.ports.harness import SessionHarness
from starpulse.sessions.ports.notify import Registration

#: The terminal adapter each value of the config's `terminal` names.
TERMINALS = {"tmux": TmuxTerminal, "plain": PlainTerminal, "herdr": HerdrTerminal}


def served(config: Config) -> str:
    """StarPulse's address for a session on this machine: `STARPULSE_URL`, else the config's `port`."""
    return os.environ.get("STARPULSE_URL") or f"http://127.0.0.1:{config.port}"


def _ways_back(config: Config) -> tuple[dict[str, str], dict[str, str]]:
    """StarPulse's addresses that an SSH account's machine reaches through its connection, and what else a session there
    needs to send its telemetry to the intake among them."""
    way_back = {"STARPULSE_URL": served(config)}
    if not (config.claude_code and (receiver := config.receiver_address)):
        return way_back, {}
    host, port = receiver
    exported = telemetry(f"http://[{host}]" if ":" in host else f"http://{host}", port)
    way_back["OTEL_EXPORTER_OTLP_ENDPOINT"] = exported.pop("OTEL_EXPORTER_OTLP_ENDPOINT")
    return way_back, exported


def account_routes(config: Config) -> AccountRoutes:
    """Each account's multiplexer adapter, as `config` names it."""
    states = AccountStates(buckets.state(config))
    return routed(config.accounts, config.terminal_written, states, *_ways_back(config))


def gone_ender(
    config: Config, log: EventLog, command: Callable[[str, str], bool] | None
) -> Callable[[str, str], bool] | None:
    """What ends the sessions of a task the scheduler found gone: its accounts' adapters and `command`."""
    return account_routes(config).ender(log.engine, command, idle_only=False)


def opens_sessions(config: Config) -> bool:
    """Whether StarPulse opens a session by itself: in the terminal, or through an account's adapter."""
    return TERMINALS[config.terminal].automatic or any(account.adapter for account in config.accounts)


def reopener(
    config: Config, harness: SessionHarness, log: EventLog, base: Path
) -> Callable[[Registration, str], bool] | None:
    """The resume a config with no `[bridge] resume` uses; None when it opens no session by itself."""
    if not (config.start_sessions and opens_sessions(config)):
        return None
    terminal = TERMINALS[config.terminal]()
    lines = directory(base, config.bridge.sessions_dir)
    return terminal_reopen(
        harness, terminal, log.engine, config.accounts, served(config), lines, account_routes(config)
    )


def stale_restart(
    config: Config, harness: SessionHarness, state: Bucket, feed: Callable[[], BoardFeed | None]
) -> Callable[[str, str], bool] | None:
    """What restarts a task's session that holds stale tools: `[bridge] restart`, else an ask of the task actor, as
    `POST /api/v1/tasks/{id}:restart` makes. None when nothing could reopen the session it stops."""
    if configured := harness.end_with(config.bridge.restart):
        return configured
    reopens = config.bridge.resume or opens_sessions(config)
    if not (config.task_actor and config.start_sessions and reopens):
        return None

    def ask(task: str, lane: str = "") -> bool:
        board = feed()
        row = board.task(task, lean=True) if board else None
        holder = str((row or {}).get("assignee") or "")
        return bool(holder) and start_requests.ask_restart(state, holder, task)

    return ask
