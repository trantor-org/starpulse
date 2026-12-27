"""What the config says reopens a session no command was named for: the board's own terminal."""

import os
from collections.abc import Callable
from pathlib import Path

from starpulse.board.model.board_feed import BoardFeed
from starpulse.event_log import start_requests
from starpulse.event_log.bucket import Bucket
from starpulse.event_log.event_log import EventLog
from starpulse.runtime.config import Config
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


def reopener(
    config: Config, harness: SessionHarness, log: EventLog, base: Path
) -> Callable[[Registration, str], bool] | None:
    """The resume a config with no `[bridge] resume` uses; None when it opens no terminal by itself."""
    if not (config.start_sessions and TERMINALS[config.terminal].automatic):
        return None
    terminal = TERMINALS[config.terminal]()
    lines = directory(base, config.bridge.sessions_dir)
    return terminal_reopen(harness, terminal, log.engine, config.accounts, served(config), lines)


def stale_restart(
    config: Config, harness: SessionHarness, state: Bucket, feed: Callable[[], BoardFeed | None]
) -> Callable[[str, str], bool] | None:
    """What restarts a task's session that holds stale tools: `[bridge] restart`, else an ask of the task actor, as
    `POST /api/v1/tasks/{id}:restart` makes. None when nothing could reopen the session it stops."""
    if configured := harness.end_with(config.bridge.restart):
        return configured
    reopens = config.bridge.resume or TERMINALS[config.terminal].automatic
    if not (config.task_actor and config.start_sessions and reopens):
        return None

    def ask(task: str, lane: str = "") -> bool:
        board = feed()
        row = board.task(task, lean=True) if board else None
        holder = str((row or {}).get("assignee") or "")
        return bool(holder) and start_requests.ask_restart(state, holder, task)

    return ask
