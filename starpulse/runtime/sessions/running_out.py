"""A session at work when posted usage fills its account leaves it: the task actor reports it stopped on that limit
once its turn ends, so the account pick's `outOfUsage` decides what follows."""

import time
from collections.abc import Callable

from starpulse.board.model.board_feed import BoardFeed
from starpulse.contracts.sessions.account_pick import AccountRule
from starpulse.event_log.asks import usage_limits
from starpulse.event_log.log.event_log import EventLog
from starpulse.event_log.state.bucket import Bucket
from starpulse.event_log.wakes.wake import StopEvent
from starpulse.runtime.config.loading import Config
from starpulse.runtime.sessions.opening import account_of, bound_to, resets_at
from starpulse.runtime.sessions.reopen import usage_of
from starpulse.scheduler.model.account_pick import AccountPickSetting
from starpulse.sessions.account_pick import own_choice
from starpulse.sessions.ports.harness import FULL_AT, unreset


def _filled(state: Bucket) -> dict[str, float]:
    """The meters whose posted usage fills a window that has not reset, each with the latest epoch one of those resets."""
    now = time.time()
    return {
        meter: max(resets)
        for meter, windows in usage_limits.usage(state).items()
        if (resets := [w["resets_at"] for w in unreset(windows, now).values() if w["used_percentage"] >= FULL_AT])
    }


def ran_out(
    config: Config, log: EventLog, state: Bucket, feed: BoardFeed, task: str, heard: str = ""
) -> tuple[str, float] | None:
    """The session of `task` that is to leave its account, and the epoch that account has usage again. None while posted
    usage leaves it room, for another session than `heard` when that names one, for a manual target, which may be used
    out of usage, for a session no account's adapter opened, which nothing could close, and on a StarPulse that starts
    none."""
    if not (config.start_sessions and _filled(state)):
        return None
    row = bound_to(log, task)
    if row is None or not row.terminal or (heard and heard not in (row.session, row.runs)):
        return None
    if (account := account_of(config, row)) is None:
        return None
    if own_choice(AccountPickSetting(log).get(), account.name).rule is AccountRule.MANUAL_TARGET:
        return None
    used = usage_of(config, log, state, lambda: feed, account.harness, task)(account)
    if not used.full or used.pool:  # a pool keeps its own rule: only a start is held
        return None
    return row.session, resets_at(state, account, used)


def follow_filled(filled: Callable[[], None], state: Bucket, stop: StopEvent) -> None:
    """Call `filled` each time posted usage fills a meter it had not, or whose full windows have reset since it was last
    heard, and once at start for one already full."""
    seen: dict[str, float] = {}

    def changed() -> None:
        full = _filled(state)
        now = time.time()
        if any(meter not in seen or seen[meter] <= now for meter in full):
            filled()
        seen.clear()  # after `filled`, so one that raised is tried again
        seen.update(full)

    usage_limits.follow_usage(changed, state, stop)
