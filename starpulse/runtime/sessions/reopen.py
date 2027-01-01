"""What the config says opens a session: each account's multiplexer adapter."""

import functools
import os
from collections.abc import Callable, Sequence
from functools import partial
from pathlib import Path

from sqlalchemy import Engine

from starpulse.board.model.board_feed import BoardFeed
from starpulse.cli.setup.harness_setup import telemetry
from starpulse.contracts.sessions.account_pick import AccountChoice
from starpulse.contracts.sessions.signals import CLAUDE_CODE
from starpulse.event_log.asks import start_requests, usage_limits
from starpulse.event_log.log.event_log import EventLog
from starpulse.event_log.sessions import tasks as session_tasks
from starpulse.event_log.state.bucket import Bucket
from starpulse.event_log.tasks.incident_scope import token
from starpulse.runtime.collaborators import buckets
from starpulse.runtime.config.loading import Config
from starpulse.scheduler.model.account_pick import AccountPickSetting
from starpulse.scheduler.model.full_accounts import FullAccountsSetting
from starpulse.sessions.account_pick import pick_account, resume_takes_full
from starpulse.sessions.adapters.outbound.account_routes import AccountRoutes, AccountStates
from starpulse.sessions.adapters.outbound.account_routes import account_routes as routed
from starpulse.sessions.adapters.outbound.registry import Registry, directory
from starpulse.sessions.adapters.outbound.restarts import HarnessRestarts, account_reopen, account_reopens
from starpulse.sessions.ports.harness import NO_MACHINE, Account, AccountUsage, Reach, SessionHarness
from starpulse.sessions.ports.multiplexer import Multiplexer, MultiplexerError, SessionReach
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


def finding_machine(
    config: Config, engine: Engine, harness: SessionHarness, config_dir: Callable[[str], str | None] = lambda _: None
) -> Reach:
    """`reaching_machine`, by the settings folder `config_dir` says too; else, for a session StarPulse knows whose account
    neither tells, as one a person opened, the account on whose machine `harness` finds its transcript,
    `MultiplexerError` when none does and one that could hold it cannot be read."""
    if not opens_sessions(config):
        return NO_MACHINE
    routes = functools.cache(partial(account_routes, config))
    found: dict[str, tuple[Account, Multiplexer]] = {}

    def reach(session: str) -> tuple[Account, Multiplexer] | None:
        if machine := routes().machine_of(engine, session, config.accounts, config_dir(session), harness.name):
            return machine
        if session in found or not session_tasks.session_row(engine, session):  # a person's name has no transcript
            return found.get(session)
        unread: MultiplexerError | None = None
        for account in config.accounts:
            if account.harness == harness.name and (route := routes().of(account)):
                try:
                    if harness.transcript_written(session, lambda _, there=(account, route): there) is not None:
                        return found.setdefault(session, (account, route))
                except MultiplexerError as error:
                    unread = error
        if unread:
            raise unread
        return None

    return reach


def scheduler_reach(config: Config, log: EventLog) -> Reach:
    """What finds the machine of a session of the configured harness, for the scheduler."""
    return finding_machine(config, log.engine, config.session_harness())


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


def usage_of(
    config: Config, state: Bucket, feed: Callable[[], BoardFeed], harness: str, task: str
) -> Callable[[Account], AccountUsage]:
    """What an account of `harness` reports for the model `task` runs on."""
    runs = config.harnesses.runs_on(harness, *shown(feed)(task)) if config.harnesses else None
    return partial(
        config.session_harnesses()[harness].account_usage,
        usage=usage_limits.usage(state),
        model=runs[0] if runs else None,
    )


def has_usage(
    log: EventLog,
    state: Bucket,
    accounts: Sequence[Account],
    usage: Callable[[Account], AccountUsage],
    *,
    fresh: bool = False,
) -> bool:
    """Whether a task may take one of `accounts`, all one harness's: not stopped on a limit, its pool not spent, and not
    full unless Admin takes full accounts, which a `fresh` task, one with no session, may take and any other only as the
    manual target. An account at its session limit or down only makes the start wait."""
    if not accounts:
        return False
    spent = (account.name for account in accounts if usage(account).pool)
    refusing = {*usage_limits.held(state, accounts[0].harness), *spent}
    if pick_account(accounts, refusing, usage, AccountChoice(), False) is not None:
        return True
    full = FullAccountsSetting(log).get()
    if fresh:
        return full and pick_account(accounts, refusing, usage, AccountChoice(), True) is not None
    stored = AccountPickSetting(log).get()
    return resume_takes_full(stored, full) and pick_account(accounts, refusing, usage, stored, True) is not None


def usable_account(config: Config, log: EventLog, feed: Callable[[], BoardFeed]) -> Callable[[Account, str], bool]:
    """Whether an account has usage left for a session to be resumed on it, on its task's model."""
    state = buckets.state(config)

    def usable(account: Account, session: str) -> bool:
        task = session_tasks.task_of(log.engine, session) or ""
        return has_usage(log, state, [account], usage_of(config, state, feed, account.harness, task))

    return usable


def session_reach(
    config: Config, routes: AccountRoutes, log: EventLog, harness: str, feed: Callable[[], BoardFeed]
) -> SessionReach:
    """What reaches each session of `harness` on its account's machine, resuming none on an account out of usage."""
    return routes.sessions(
        log.engine,
        harness,
        config.accounts,
        starts=config.start_sessions,
        state=buckets.state(config),
        usable=usable_account(config, log, feed),
    )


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
        usable=usable_account(config, log, feed),
    )


def restarts(
    config: Config, harness: SessionHarness, log: EventLog, base: Path, feed: Callable[[], BoardFeed]
) -> HarnessRestarts:
    """What restarts a session on its account, on its task's model and effort; it stops none its account's adapter
    cannot reopen, or whose account is out of usage."""
    routes = account_routes(config)
    registry = Registry(directory(base, config.bridge.sessions_dir))

    def config_dir(session: str) -> str | None:
        return registration.config_dir if (registration := registry.get(token(session))) else None

    return HarnessRestarts(
        harness,
        reopener(config, harness, log, base, feed),
        opens_sessions(config),
        account_reopens(harness, log.engine, config.accounts, routes, usable_account(config, log, feed)),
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
