"""What the config says opens a session: each account's multiplexer adapter, else the board's own terminal."""

import os
from collections.abc import Callable
from functools import cache
from pathlib import Path

from starpulse.board.model.board_feed import BoardFeed
from starpulse.event_log import start_requests
from starpulse.event_log.bucket import Bucket
from starpulse.event_log.event_log import EventLog
from starpulse.runtime.config import Config
from starpulse.sessions.adapters.outbound.account_routes import AccountRoutes
from starpulse.sessions.adapters.outbound.multiplexer_herdr import HerdrMultiplexer
from starpulse.sessions.adapters.outbound.multiplexer_ssh import SshMultiplexer
from starpulse.sessions.adapters.outbound.registry import directory
from starpulse.sessions.adapters.outbound.restarts import terminal_reopen
from starpulse.sessions.adapters.outbound.terminal_herdr import HerdrTerminal
from starpulse.sessions.adapters.outbound.terminal_plain import PlainTerminal
from starpulse.sessions.adapters.outbound.terminal_tmux import TmuxTerminal
from starpulse.sessions.ports.harness import Account, SessionHarness
from starpulse.sessions.ports.multiplexer import Multiplexer
from starpulse.sessions.ports.notify import Registration

#: The terminal adapter each value of the config's `terminal` names.
TERMINALS = {"tmux": TmuxTerminal, "plain": PlainTerminal, "herdr": HerdrTerminal}


def served(config: Config) -> str:
    """StarPulse's address for a session on this machine: `STARPULSE_URL`, else the config's `port`."""
    return os.environ.get("STARPULSE_URL") or f"http://127.0.0.1:{config.port}"


@cache
def _ssh(
    harness: str, host: str, user: str, port: int | None, key: str, env: tuple[tuple[str, str], ...]
) -> Multiplexer:
    """One per machine a process reaches, so each keeps one connection."""
    return SshMultiplexer(host, user=user, port=port, key=Path(key) if key else None, harness=harness, env=dict(env))


def _adapter(account: Account) -> Multiplexer:
    if account.adapter == "herdr":
        return HerdrMultiplexer(Path(account.socket_path))
    env = tuple(sorted(account.env.items()))
    return _ssh(account.harness, account.ssh_host, account.ssh_user, account.ssh_port, account.ssh_key, env)


def account_routes(config: Config) -> AccountRoutes:
    """Each account's multiplexer adapter, as `config` names it."""
    adapters = {(each.harness, each.name): _adapter(each) for each in config.accounts if each.adapter}
    return AccountRoutes(adapters, config.terminal_written)


def gone_ender(
    config: Config, log: EventLog, command: Callable[[str, str], bool] | None
) -> Callable[[str, str], bool] | None:
    """What ends the sessions of a task the scheduler found gone: its accounts' adapters and `command`."""
    return account_routes(config).ender(log.engine, command, idle_only=False)


def _reopens(config: Config) -> bool:
    """Whether StarPulse opens a session by itself: in the terminal, or through an account's adapter."""
    return TERMINALS[config.terminal].automatic or any(account.adapter for account in config.accounts)


def reopener(
    config: Config, harness: SessionHarness, log: EventLog, base: Path
) -> Callable[[Registration, str], bool] | None:
    """The resume a config with no `[bridge] resume` uses; None when it opens no session by itself."""
    if not (config.start_sessions and _reopens(config)):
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
    reopens = config.bridge.resume or _reopens(config)
    if not (config.task_actor and config.start_sessions and reopens):
        return None

    def ask(task: str, lane: str = "") -> bool:
        board = feed()
        row = board.task(task, lean=True) if board else None
        holder = str((row or {}).get("assignee") or "")
        return bool(holder) and start_requests.ask_restart(state, holder, task)

    return ask
