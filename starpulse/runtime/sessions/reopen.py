"""What the config says opens a session: each account's multiplexer adapter."""

import functools
import logging
import os
import uuid
from collections.abc import Callable, Collection, Mapping, Sequence
from contextlib import suppress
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
from starpulse.sessions import identity
from starpulse.sessions.account_pick import pick_account, resume_takes_full
from starpulse.sessions.adapters.outbound.account_routes import AccountRoutes, AccountStates
from starpulse.sessions.adapters.outbound.account_routes import account_routes as routed
from starpulse.sessions.adapters.outbound.registry import Registry, directory
from starpulse.sessions.adapters.outbound.restarts import HarnessRestarts, account_reopen, account_reopens
from starpulse.sessions.ports.accounts import SessionRoutes
from starpulse.sessions.ports.harness import (
    NO_MACHINE,
    Account,
    AccountUsage,
    Reach,
    SessionHarness,
    runs_on_machine,
    without_inbox,
)
from starpulse.sessions.ports.multiplexer import Multiplexer, MultiplexerError, SessionReach
from starpulse.sessions.ports.notify import Registration
from starpulse.sessions.profile import Default, Launch, launch_of

logger = logging.getLogger(__name__)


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


def reaching_machine(
    config: Config,
    engine: Engine,
    harness: str | Collection[str] = CLAUDE_CODE,
    config_dir: Callable[[str], str | None] = lambda _: None,
) -> Reach:
    """`finding_machine` for a session of `harness`, or of one of them, each adapter built at the first session asked."""
    if not opens_sessions(config):
        return NO_MACHINE
    harnesses = functools.cache(config.session_harnesses)
    finding = functools.cache(lambda name: finding_machine(config, engine, harnesses()[name], config_dir))
    names = (harness,) if isinstance(harness, str) else tuple(harness)

    def reach(session: str) -> tuple[Account, Multiplexer] | None:
        return next(filter(None, (finding(name)(session) for name in names)), None)

    return reach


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
        if machine := _account_holding(config, routes(), harness, session):
            found[session] = machine
        return machine

    return reach


def _account_holding(
    config: Config, routes: AccountRoutes, harness: SessionHarness, session: str
) -> tuple[Account, Multiplexer] | None:
    unread: MultiplexerError | None = None
    for account in config.accounts:
        if account.harness == harness.name and (route := routes.of(account)):
            try:
                if harness.transcript_written(session, lambda _, there=(account, route): there) is not None:
                    return account, route
            except MultiplexerError as error:
                unread = error
    if unread:
        raise unread
    return None


def _held_unlisted(
    config: Config, routes: AccountRoutes, harnesses: Mapping[str, SessionHarness], session: str
) -> tuple[str, tuple[Account, Multiplexer]] | None:
    """The harness listing no sessions, and its account, on whose machine `session`, an id no row names, has its
    transcript, as a session has before its claim; None for a person's name, and where no machine that answers has it."""
    try:
        uuid.UUID(session)
    except ValueError:
        return None
    for name in without_inbox(harnesses):
        with suppress(MultiplexerError):  # a machine that cannot be read says nothing of an id nothing else names
            if machine := _account_holding(config, routes, harnesses[name], session):
                return name, machine
    return None


def running_unlisted(config: Config, engine: Engine, routes: SessionRoutes) -> Callable[[str], bool | None]:
    """Whether a session of a harness that lists no running sessions runs: as the adapter that opened it says, else, for
    one a person opened, as `runs_on_machine` says of its account's machine, one bound to a task that cannot be read
    counting as running. None for a session of any other harness, and for one no account's
    machine is known to hold."""
    harnesses = functools.cache(config.session_harnesses)
    unlisted = functools.cache(lambda: without_inbox(harnesses()))
    finding = functools.cache(lambda name: finding_machine(config, engine, harnesses()[name]))
    accounts = functools.cache(partial(account_routes, config))

    def running(session: str) -> bool | None:
        found = session_tasks.session_row(engine, session)
        if found and found[0] not in unlisted():
            return None
        if found and (says := routes.running(engine, session)) is not None:
            return says
        try:
            if found:
                name, machine = found[0], finding(found[0])(session)
            elif opens_sessions(config) and not identity.current().live(session):
                name, machine = _held_unlisted(config, accounts(), harnesses(), session) or ("", None)
            else:
                return None
        except MultiplexerError as error:  # unread is not ended
            logger.warning("cannot tell whether session %s runs: %s", session, error)
            return True
        return runs_on_machine(harnesses()[name], session, lambda _: machine) if machine else None

    return running


def session_harness(config: Config, engine: Engine) -> Callable[[str], str]:
    """The harness of a session: its row's, else the one that lists it running, else the one that lists none and whose
    account's machine holds its transcript, else the selected one."""
    harnesses = functools.cache(config.session_harnesses)

    def of(session: str) -> str:
        if named := session_tasks.harness_bound(engine, session) or identity.harness_of(session, ""):
            return named
        if opens_sessions(config) and (held := _held_unlisted(config, account_routes(config), harnesses(), session)):
            return held[0]
        return config.harness

    return of


def scheduler_reach(config: Config, log: EventLog) -> Reach:
    """What finds the machine of a session of the configured harness, for the scheduler."""
    return finding_machine(config, log.engine, config.session_harness())


def gone_ender(config: Config, log: EventLog) -> Callable[[str, str], bool] | None:
    """What ends the sessions of a task the scheduler found gone: its accounts' adapters."""
    return account_routes(config).ender(log.engine)


def opens_sessions(config: Config) -> bool:
    """Whether StarPulse opens a session by itself: whether an account names an adapter."""
    return any(account.adapter for account in config.accounts)


def defaults_of(feed: Callable[[], BoardFeed]) -> Callable[[str], Default]:
    """The default tier and effort of a task's kind and size, as the board holds them; neither for no such task."""

    def read(task: str) -> Default:
        return Default(*feed().launch_default(task))

    return read


def next_launch(config: Config, log: EventLog, feed: Callable[[], BoardFeed], harness: str, task: str) -> Launch:
    """What a session of `harness` that replaces `task`'s last one starts on, the task's default with none."""
    previous = session_tasks.last_ran(log.engine, task) if task else None
    return launch_of(config.harnesses, harness, (None, None), previous, defaults_of(feed)(task))


def _asked(config: Config, harness: str, log: EventLog, session: str) -> tuple[str, start_requests.Profile] | None:
    """The change of pair asked for `session`, and its task; None for none."""
    if not (task := session_tasks.task_of(log.engine, session)):
        return None
    wanted = start_requests.asked_profile(buckets.state(config), task)
    row = session_tasks.row_of(log.engine, harness, session) if wanted else None
    return (task, wanted) if wanted and row and row.id == wanted.record else None


def session_model(
    config: Config, harness: str, log: EventLog, feed: Callable[[], BoardFeed], *, restarting: bool = False
) -> Callable[[str], tuple[str, str | None] | None]:
    """The `--model` and `--effort` `harness` reopens a session on: the pair its row holds, else its task's default. With
    `restarting`, a change of pair asked for it comes first, as only its restart applies one."""

    def of(session: str) -> tuple[str, str | None] | None:
        if not config.harnesses or not (task := session_tasks.task_of(log.engine, session)):
            return None
        known = config.harnesses.harnesses.get(harness)
        if restarting and (found := _asked(config, harness, log, session)):
            return known.launched(found[1].model, found[1].effort) if known else None
        row = session_tasks.row_of(log.engine, harness, session)
        if row and row.model:
            return known.launched(row.model, row.effort) if known else None
        return next_launch(config, log, feed, harness, task).agent

    return of


def profile_applied(config: Config, harness: str, log: EventLog) -> Callable[[str, float], None]:
    """Record the change of pair asked for a session that a restart reopened, and drop it."""

    def applied(session: str, at: float) -> None:
        if not (found := _asked(config, harness, log, session)):
            return
        task, wanted = found
        pair = (wanted.model, wanted.effort)
        session_tasks.change_profile(log.engine, harness, session, *pair, wanted.reason, at, asked=True)
        start_requests.ask_profile(buckets.state(config), task, None)

    return applied


def usage_of(
    config: Config, log: EventLog, state: Bucket, feed: Callable[[], BoardFeed], harness: str, task: str
) -> Callable[[Account], AccountUsage]:
    """What an account of `harness` reports for the model `task`'s next session runs on."""
    runs = next_launch(config, log, feed, harness, task).agent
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
        return has_usage(log, state, [account], usage_of(config, log, state, feed, account.harness, task))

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
    config: Config,
    harness: SessionHarness,
    log: EventLog,
    base: Path,
    feed: Callable[[], BoardFeed],
    *,
    restarting: bool = False,
) -> Callable[[Registration, str], bool] | None:
    """What reopens an ended session's conversation on the model and effort its row holds, or with `restarting` on the
    ones asked for it; None when the config opens no session by itself."""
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
        agent=session_model(config, harness.name, log, feed, restarting=restarting),
        applied=profile_applied(config, harness.name, log) if restarting else lambda session, at: None,
        usable=usable_account(config, log, feed),
    )


def restarts(
    config: Config, harness: SessionHarness, log: EventLog, base: Path, feed: Callable[[], BoardFeed]
) -> HarnessRestarts:
    """What restarts a session on its account, on the model and effort its row holds; it stops none its account's adapter
    cannot reopen, or whose account is out of usage."""
    routes = account_routes(config)
    registry = Registry(directory(base, config.bridge.sessions_dir))

    def config_dir(session: str) -> str | None:
        return registration.config_dir if (registration := registry.get(token(session))) else None

    return HarnessRestarts(
        harness,
        reopener(config, harness, log, base, feed, restarting=True),
        opens_sessions(config),
        account_reopens(harness, log.engine, config.accounts, routes, usable_account(config, log, feed)),
        log.engine,
        config.accounts,
        routes,
        config_dir,
        finding_machine(config, log.engine, harness, config_dir),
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


def running_elsewhere(config: Config, engine: Engine, routes: SessionRoutes, mine: str) -> Callable[[str], str]:
    """The harness other than `mine` that runs a session, empty for none: an ended one is run by no harness."""
    live = identity.live_through(running_unlisted(config, engine, routes))
    harness_of = session_harness(config, engine)

    def elsewhere(session: str) -> str:
        harness = harness_of(session) if live(session) else mine
        return "" if harness == mine else harness

    return elsewhere
