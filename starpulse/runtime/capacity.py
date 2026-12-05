"""Sessions' capacity as each process that starts a session composes it: the scheduler's settings give the limits, and
its run ledger with the board feed the slot holders, as no context imports both."""

from collections.abc import Callable

from starpulse.board.model.board_feed import BoardFeed
from starpulse.event_log.event_log import EventLog
from starpulse.event_log.wake import StopEvent
from starpulse.scheduler.model.capacity_limits import CapacityLimitSetting
from starpulse.scheduler.model.config import Scheduler
from starpulse.scheduler.model.harness_setting import HarnessSetting
from starpulse.scheduler.model.inputs import slot_holders
from starpulse.scheduler.model.session_caps import SessionCapSetting
from starpulse.scheduler.model.settings import WAKE
from starpulse.scheduler.model.state import INFLIGHT_KEY, SchedulerState
from starpulse.sessions.adapters.outbound.probe import LocalProbe
from starpulse.sessions.capacity import Capacity


def session_capacity(config: Scheduler, log: EventLog, feed: BoardFeed) -> Capacity:
    """The selected harness's capacity under `config`, with the Admin overrides and the harness read at each ask."""
    policy = config.with_overrides(SessionCapSetting(log).get, CapacityLimitSetting(log).get)
    harness = HarnessSetting(log)
    state = SchedulerState(log)

    def limits() -> dict[str, float]:
        return {**policy.effective_limits(), "sessions": policy.session_limit(harness.get())}

    def holders() -> set[str]:
        return slot_holders(feed.scheduled_tasks(), feed.roles.working, state.inflight(), harness.get())

    return Capacity(log, limits, LocalProbe(), holders)


def follow_room(changed: Callable[[], None], log: EventLog, stop: StopEvent) -> None:
    """Call `changed` for each write that can make room: an Admin setting, or a change to the scheduler's runs."""
    log.follow_state(WAKE, changed, stop, thread_name="sessions-room-settings")
    log.follow_state(INFLIGHT_KEY, changed, stop, thread_name="sessions-room-runs")
