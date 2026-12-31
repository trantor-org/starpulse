"""What the config says opens a session: each account's multiplexer adapter."""

import functools
import os
from collections.abc import Callable
from functools import partial
from pathlib import Path

from sqlalchemy import Engine

from starpulse.board.model.board_feed import BoardFeed
from starpulse.cli.setup.harness_setup import telemetry
from starpulse.contracts.sessions.signals import CLAUDE_CODE
from starpulse.event_log.asks import start_requests
from starpulse.event_log.log.event_log import EventLog
from starpulse.event_log.sessions import tasks as session_tasks
from starpulse.event_log.state.bucket import Bucket
from starpulse.event_log.tasks.incident_scope import token
from starpulse.runtime.collaborators import buckets
from starpulse.runtime.config.loading import Config
from starpulse.sessions.adapters.outbound.account_routes import AccountRoutes, AccountStates
from starpulse.sessions.adapters.outbound.account_routes import account_routes as routed
from starpulse.sessions.adapters.outbound.registry import Registry, directory
from starpulse.sessions.adapters.outbound.restarts import HarnessRestarts, account_reopen, account_reopens
from starpulse.sessions.ports.harness import NO_MACHINE, Reach, SessionHarness
from starpulse.sessions.ports.notify import Registration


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
    return routed(config.accounts, states, *_ways_back(config))


def reaching_machine(config: Config, engine: Engine, harness: str = CLAUDE_CODE) -> Reach:
    """What finds the account a session of `harness` runs on and its adapter, built at the first session asked."""
    if not opens_sessions(config):
        return NO_MACHINE
    routes = functools.cache(partial(account_routes, config))
    return lambda session: routes().machine_of(engine, session, config.accounts, harness=harness)


def gone_ender(config: Config, log: EventLog) -> Callable[[str, str], bool] | None:
    """What ends the sessions of a task the scheduler found gone: its accounts' adapters."""
    return account_routes(config).ender(log.engine)


def opens_sessions(config: Config) -> bool:
    """Whether StarPulse opens a session by itself: whether an account names an adapter."""
    return any(account.adapter for account in config.accounts)


def shown(feed: Callable[[], BoardFeed]) -> Callable[[str], tuple[str | None, str | None]]:
    """The model and effort the board shows for a task, its own or its matrix cell's; neither for no such task."""

    def read(task: str) -> tuple[str | None, str | None]:
        row = feed().task(task, lean=True) or {}
        return row.get("model") or None, row.get("effort") or None

    return read


def session_model(
    config: Config, harness: str, log: EventLog, feed: Callable[[], BoardFeed]
) -> Callable[[str], tuple[str, str | None] | None]:
    """The `(model, effort)` `harness` runs a session on, as the board shows them for the task the session holds."""
    read = shown(feed)

    def of(session: str) -> tuple[str, str | None] | None:
        if not config.harnesses or not (task := session_tasks.task_of(log.engine, session)):
            return None
        return config.harnesses.runs_on(harness, *read(task))

    return of


def reopener(
    config: Config, harness: SessionHarness, log: EventLog, base: Path, feed: Callable[[], BoardFeed]
) -> Callable[[Registration, str], bool] | None:
    """What reopens an ended session's conversation on its task's model and effort, as `feed`'s board shows them;
    None when the config opens no session by itself."""
    if not (config.start_sessions and opens_sessions(config)):
        return None
    lines = directory(base, config.bridge.sessions_dir)
    return account_reopen(
        harness,
        log.engine,
        config.accounts,
        served(config),
        lines,
        account_routes(config),
        agent=session_model(config, harness.name, log, feed),
    )


def restarts(
    config: Config, harness: SessionHarness, log: EventLog, base: Path, feed: Callable[[], BoardFeed]
) -> HarnessRestarts:
    """What restarts a session on its account, on its task's model and effort; it stops none its account's adapter
    cannot reopen."""
    routes = account_routes(config)
    registry = Registry(directory(base, config.bridge.sessions_dir))

    def config_dir(session: str) -> str | None:
        return registration.config_dir if (registration := registry.get(token(session))) else None

    return HarnessRestarts(
        harness,
        reopener(config, harness, log, base, feed),
        opens_sessions(config),
        account_reopens(harness, log.engine, config.accounts, routes),
        log.engine,
        config.accounts,
        routes,
        config_dir,
    )


def stale_restart(
    config: Config, state: Bucket, feed: Callable[[], BoardFeed | None]
) -> Callable[[str, str], bool] | None:
    """What restarts a task's session that holds stale tools: an ask of the task actor, as
    `POST /api/v1/tasks/{id}:restart` makes. None when nothing could reopen the session it stops."""
    if not (config.task_actor and config.start_sessions and opens_sessions(config)):
        return None

    def ask(task: str, lane: str = "") -> bool:
        board = feed()
        row = board.task(task, lean=True) if board else None
        holder = str((row or {}).get("assignee") or "")
        return bool(holder) and start_requests.ask_restart(state, holder, task)

    return ask
