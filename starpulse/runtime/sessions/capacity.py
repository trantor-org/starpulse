"""Sessions' capacity as each process that starts a session composes it: the scheduler's settings give the limits, and
its in-flight runs with the board feed the slot holders, as no context imports both."""

from collections.abc import Callable
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import Any

from starpulse.board.model.board_feed import BoardFeed
from starpulse.contracts.sessions.harness import ROOM_ALERTED
from starpulse.contracts.values.store_values import Dimension
from starpulse.event_log.asks import usage_limits
from starpulse.event_log.log.event_log import EventLog
from starpulse.event_log.sessions import lines as session_lines
from starpulse.event_log.sessions import tasks as session_tasks
from starpulse.event_log.sessions.unreached import Unreached
from starpulse.event_log.state import declared, kept
from starpulse.event_log.state.bucket import Bucket
from starpulse.event_log.wakes.wake import StopEvent
from starpulse.harness.model.harness import HARNESS
from starpulse.runtime.collaborators import buckets
from starpulse.runtime.config.loading import Config
from starpulse.runtime.sessions.opening import opening
from starpulse.runtime.sessions.reopen import account_routes
from starpulse.scheduler.model.admission import places
from starpulse.scheduler.model.capacity_limits import CapacityLimitSetting
from starpulse.scheduler.model.full_accounts import FullAccountsSetting
from starpulse.scheduler.model.harness_setting import HarnessSetting
from starpulse.scheduler.model.inputs import slot_holders
from starpulse.scheduler.model.session_caps import SessionCapSetting
from starpulse.scheduler.model.settings import WAKE
from starpulse.scheduler.model.state import HARNESS_HOLDS_KEY, INFLIGHT_KEY, SchedulerState
from starpulse.sessions.adapters.outbound import held_lines
from starpulse.sessions.adapters.outbound.account_routes import AccountRoutes, Accounts, AccountStates
from starpulse.sessions.adapters.outbound.probe import LocalProbe
from starpulse.sessions.adapters.outbound.registry import directory
from starpulse.sessions.capacity import Capacity
from starpulse.sessions.ports.notify import Registration


def session_capacity(
    config: Config, log: EventLog, state: Bucket, feed: BoardFeed, accounts: Callable[[], bool] = lambda: True
) -> Capacity:
    """Each harness's capacity under `config`, judged for the one a start opens on (`opening`), with the Admin overrides
    and the selected harness read at each ask. `accounts` is whether the account-room alert leaves room: it binds its
    harness's starts unless Admin's `fullAccounts` is on."""
    policy = config.scheduler.with_overrides(SessionCapSetting(log).get, CapacityLimitSetting(log).get)
    harness = HarnessSetting(log)
    scheduler = SchedulerState(state)
    full_accounts = FullAccountsSetting(log)

    def limits(on: str) -> dict[str, float]:
        return {**policy.effective_limits(), Dimension.SESSIONS: policy.session_limit(on)}

    def holders(on: str) -> set[str]:
        ended = feed.ended_in(HARNESS.name, feed.roles.working)
        live = {task: row.harness for task, row in session_tasks.unended(log.engine).items()}
        tasks, runs = feed.scheduled_tasks(), scheduler.inflight()
        return slot_holders(tasks, feed.roles.working, runs, harness.get(), ended, live, on)

    def room(on: str) -> bool:
        return on != ROOM_ALERTED or full_accounts.get() or accounts()

    def order() -> dict[str, tuple[Any, ...]]:
        done = feed.roles.resting_end  # the same order as the loop's picks
        return places(
            [task for task in feed.scheduled_tasks() if task["state"] != done], policy, feed.milestone_progress()
        )

    return Capacity(
        state,
        limits,
        LocalProbe(config.scheduler.cpu_excluded_groups),
        holders,
        room,
        order,
        log.holding,
        opening(config, log, state, feed),
        harness.get,
        scheduler.harness_holds,
    )


def account_sessions(log: EventLog, feed: BoardFeed) -> Callable[[str], dict[str, str]]:
    """Each task holding a slot with a live session of the harness asked, to the account it runs on; one whose row names
    no account counts for the board alone. A Ready task's session is launched and not yet claimed; a task past In
    Progress or waiting holds no slot."""

    def running(harness: str) -> dict[str, str]:
        slots = {t["id"] for t in feed.scheduled_tasks() if t["state"] in (feed.roles.ready, feed.roles.working)}
        return {
            task: row.account
            for task, row in session_tasks.unended(log.engine).items()
            if task in slots and row.harness == harness and row.account
        }

    return running


def account_seams(config: Config, log: EventLog, feed: BoardFeed) -> tuple[Accounts, AccountRoutes]:
    """The accounts the server answers, and the routes that reach them."""
    routes = account_routes(config)
    abilities = {name: harness.abilities for name, harness in config.session_harnesses().items()}
    accounts = Accounts(
        config.accounts,
        AccountStates(buckets.state(config)),
        routes,
        abilities,
        live=account_sessions(log, feed),
        usage=lambda: usage_limits.usage(buckets.state(config)),
        ids=partial(declared.account_ids, log.engine),
    )
    return accounts, routes


def inbox_registration(
    config: Config,
    base: Path,
    log: EventLog,
    routes: AccountRoutes,
    record: Callable[[Registration], None],
    report: Callable[[str, str, datetime, bool], None],
    unreached: Unreached,
) -> Callable[[Registration], None]:
    """What a session's posted inbox does: `record` keeps it, the session's mark in `unreached` goes when it says another
    settings folder than the refused one, and the session is handed the line held for it, by the bridge when the
    account's route refuses it now."""
    lines = directory(base, config.bridge.sessions_dir)
    hand = partial(routes.hand_line, lines, queue=partial(session_lines.publish, log))

    def recorded(posted: Registration) -> None:
        record(posted)
        unreached.registered(log.engine, posted.session, posted.config_dir)

    return held_lines.registration(recorded, hand, report)


def follow_room(changed: Callable[[], None], state: Bucket, stop: StopEvent) -> None:
    """Call `changed` for each write that can make room, and once now for each: an Admin setting, or a change to the
    scheduler's runs or harness pauses."""
    kept.follow(state, WAKE, changed, stop)
    kept.follow(state, HARNESS_HOLDS_KEY, changed, stop)
    kept.follow(state, INFLIGHT_KEY, changed, stop)
