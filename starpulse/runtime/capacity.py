"""Sessions' capacity as each process that starts a session composes it: the scheduler's settings give the limits, and
its in-flight runs with the board feed the slot holders, as no context imports both."""

from collections.abc import Callable
from typing import Any

from starpulse.board.model.board_feed import BoardFeed
from starpulse.event_log import kept
from starpulse.event_log.bucket import Bucket
from starpulse.event_log.event_log import EventLog
from starpulse.event_log.wake import StopEvent
from starpulse.harness.model.harness import HARNESS
from starpulse.scheduler.model.admission import places
from starpulse.scheduler.model.capacity_limits import CapacityLimitSetting
from starpulse.scheduler.model.config import Scheduler
from starpulse.scheduler.model.full_accounts import FullAccountsSetting
from starpulse.scheduler.model.harness_setting import HarnessSetting
from starpulse.scheduler.model.inputs import slot_holders
from starpulse.scheduler.model.session_caps import SessionCapSetting
from starpulse.scheduler.model.settings import WAKE
from starpulse.scheduler.model.state import INFLIGHT_KEY, SchedulerState
from starpulse.sessions.adapters.outbound.probe import LocalProbe
from starpulse.sessions.capacity import Capacity
from starpulse.sessions.harness import ROOM_ALERTED


def session_capacity(
    config: Scheduler, log: EventLog, state: Bucket, feed: BoardFeed, accounts: Callable[[], bool] = lambda: True
) -> Capacity:
    """The selected harness's capacity under `config`, with the Admin overrides and the harness read at each ask.
    `accounts` is whether the account-room alert leaves room: it binds its harness's starts unless Admin's
    `fullAccounts` is on."""
    policy = config.with_overrides(SessionCapSetting(log).get, CapacityLimitSetting(log).get)
    harness = HarnessSetting(log)
    scheduler = SchedulerState(state)
    full_accounts = FullAccountsSetting(log)

    def limits() -> dict[str, float]:
        return {**policy.effective_limits(), "sessions": policy.session_limit(harness.get())}

    def holders() -> set[str]:
        ended = feed.ended_in(HARNESS.name, feed.roles.working)
        return slot_holders(feed.scheduled_tasks(), feed.roles.working, scheduler.inflight(), harness.get(), ended)

    def room() -> bool:
        return harness.get() != ROOM_ALERTED or full_accounts.get() or accounts()

    def order() -> dict[str, tuple[Any, ...]]:
        return places(feed.scheduled_tasks(), policy)

    return Capacity(state, limits, LocalProbe(), holders, room, order, log.holding)


def follow_room(changed: Callable[[], None], state: Bucket, stop: StopEvent) -> None:
    """Call `changed` for each write that can make room, and once now for each: an Admin setting, or a change to the
    scheduler's runs."""
    kept.follow(state, WAKE, changed, stop)
    kept.follow(state, INFLIGHT_KEY, changed, stop)
