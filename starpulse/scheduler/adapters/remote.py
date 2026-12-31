"""The scheduler's seam with `serve`: the status and the settings through the event log's store, the news of each
across through the `state` bucket (`kept`).

The scheduler worker (`starpulse worker scheduler`) runs the sampler and the dispatch loop; `serve` keeps the page and the
`/api/v1/admin` route. Both read the operator's settings (the switch, the harness, quiet hours) from the one store, so
`serve` writes them directly and only has to wake the worker:

- the worker keeps the status it computes in the store and announces it at the `PUBLISHED` key; the Board writer reads
  it there and publishes it to its feed (`follow_status`), so the page strip keeps drawing it. A status whose only news
  is a new sample (`sampledAt`, cpu and memory use) is kept at most every `SAMPLE_KEPT_S`;
- a setting `serve` writes through `Remote` is announced by writing the `WAKE` key, which the worker turns into
  a loop wake and a fresh status (`follow_wakes`);
- `Remote.served_status` is the worker's last status, read from the store for each call, with the three settings read
  from it too, so a `PUT` answers with its own change before the worker has ticked.
"""

import logging
import threading
import time
from collections.abc import Callable, Mapping
from typing import Any

from starpulse.board.model.board_feed import BoardFeed
from starpulse.contracts.sessions.account_pick import AccountRule, OutOfUsage
from starpulse.contracts.values.store_values import Dimension, LimitSource
from starpulse.event_log.asks import start_requests
from starpulse.event_log.log.event_log import EventLog
from starpulse.event_log.state import kept
from starpulse.event_log.state.bucket import Bucket
from starpulse.event_log.wakes.wake import StopEvent
from starpulse.scheduler.model.account_pick import AccountPickSetting
from starpulse.scheduler.model.capacity_limits import NAMES, CapacityLimitSetting
from starpulse.scheduler.model.config import served
from starpulse.scheduler.model.full_accounts import FullAccountsSetting
from starpulse.scheduler.model.harness_setting import HarnessSetting
from starpulse.scheduler.model.quiet_hours import QuietHoursSetting
from starpulse.scheduler.model.session_caps import SessionCapSetting
from starpulse.scheduler.model.settings import WAKE, admin_settings
from starpulse.scheduler.model.toggle import Toggle

logger = logging.getLogger(__name__)

PUBLISHED = "scheduler.published"
#: Seconds a new sample alone waits before it is kept: each kept status rewrites three large rows of the store.
SAMPLE_KEPT_S = 60.0


def _unsampled(status: dict[str, Any]) -> dict[str, Any]:
    """`status` without what every sample moves."""

    def still(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [{**row, "use": None} if row["name"] in NAMES else row for row in rows]

    moved = {key: still(status[key]) for key in ("dimensions", "blockedBy") if key in status}
    return {**status, **moved, "sampledAt": None}


def _after(delay: float, run: Callable[[], None]) -> Callable[[], None]:
    """Run `run` in `delay` seconds; returns its cancel."""
    timer = threading.Timer(delay, run)
    timer.daemon = True
    timer.start()
    return timer.cancel


def publisher(
    log: EventLog,
    state: Bucket,
    feed: BoardFeed,
    *,
    clock: Callable[[], float] = time.monotonic,
    after: Callable[[float, Callable[[], None]], Callable[[], None]] = _after,
    stop: StopEvent | None = None,
) -> Callable[[str, dict[str, Any]], None]:
    """`wire_status`'s publisher for the worker: `status` goes to the worker's feed, is kept in the store and is
    announced in the bucket; a `stop` cancels the trailing timer, which would keep it after the worker stopped."""
    lock = threading.Lock()  # the sampler, the loop and the trailing timer all write
    latest: dict[str, Any] = {}
    written: dict[str, Any] | None = None
    kept_at = 0.0
    cancel: Callable[[], None] | None = None

    def keep() -> None:
        nonlocal written, kept_at, cancel
        if cancel is not None:
            cancel()
            cancel = None
        try:
            log.put_scheduler_status(latest)
            kept.keep(state, PUBLISHED, {"at": time.time()})
        except Exception:
            logger.warning("scheduler: the status was not kept", exc_info=True)
        else:
            written, kept_at = _unsampled(latest), clock()

    def keep_trailing() -> None:
        with lock:
            if cancel is not None:  # a write since has already kept the latest
                keep()

    def halt() -> None:
        nonlocal cancel
        with lock:
            if cancel is not None:
                cancel()
                cancel = None

    if stop is not None:
        stop.listen(halt)

    def publish(kind: str, status: dict[str, Any]) -> None:
        nonlocal latest, cancel
        feed.publish(kind, status)
        with lock:
            latest = status
            wait = kept_at + SAMPLE_KEPT_S - clock()
            if _unsampled(status) != written or wait <= 0:
                keep()
            elif cancel is None and not (
                stop is not None and stop.is_set()
            ):  # the host may go quiet, with no later publish to keep this one
                cancel = after(wait, keep_trailing)

    return publish


def follow_status(log: EventLog, state: Bucket, feed: BoardFeed, stop: StopEvent) -> None:
    """Publish the worker's kept status to `feed` now, and each one it announces after, until `stop`."""

    def apply() -> None:
        if status := log.scheduler_status():
            feed.publish("scheduler", status)

    kept.follow(state, PUBLISHED, apply, stop)


def follow_wakes(
    state: Bucket, wake: Callable[[], None], stop: StopEvent, failed: Callable[[], None] | None = None
) -> None:
    """Call `wake` for each setting `serve` writes and each change of the starts waiting for room, and with `failed`,
    each start the task actor failed, each once now as well, until `stop`."""
    kept.follow(state, WAKE, wake, stop)
    start_requests.follow_waiting(wake, state, stop)
    if failed is not None:
        start_requests.follow_failed(failed, state, stop)


class Remote:
    """`serve`'s stand-in for the scheduler `Runtime` the worker holds: the same setters and status, over the log."""

    def __init__(
        self,
        log: EventLog,
        state: Bucket,
        can_start: Callable[[str], bool] = lambda _: True,
        declared: dict[str, Any] | None = None,
    ) -> None:
        self._log, self._state = log, state
        self._toggle = Toggle(log)
        self._quiet_hours = QuietHoursSetting(log)
        self._harness = HarnessSetting(log, can_start, declared)
        self._session_caps = SessionCapSetting(log)
        self._capacity_limits = CapacityLimitSetting(log)
        self._full_accounts = FullAccountsSetting(log)
        self.account_pick = AccountPickSetting(log)

    def set_enabled(self, value: bool) -> None:
        self._toggle.set(value)
        self._wake()

    def set_window(self, raw: object) -> None:
        """Keep the window (None clears it); anything but a window raises ValueError."""
        self._quiet_hours.set(raw)
        self._wake()

    def set_harness(self, raw: object) -> None:
        """Keep the harness the loop starts on; a bad name raises ValueError."""
        self._harness.set(raw)
        self._wake()

    def set_session_cap(self, raw: object) -> None:
        """Keep the selected harness's session cap (None clears it); a value `SessionCapSetting` refuses raises ValueError."""
        self._session_caps.set(self._harness.get(), raw)
        self._wake()

    def set_account_pick(
        self,
        rule: AccountRule | None = None,
        high_water_percent: int | None = None,
        target: str | None = None,
        out_of_usage: OutOfUsage | None = None,
    ) -> None:
        """Keep which account takes the next session."""
        self.account_pick.set(rule, high_water_percent, target, out_of_usage)
        self._wake()

    def set_full_accounts(self, value: bool) -> None:
        """Keep whether Claude sessions may start on an account at its cap."""
        self._full_accounts.set(value)
        self._wake()

    def set_limits(self, changes: Mapping[str, object]) -> None:
        """Keep the cpu and memory limits `changes` names (None clears one); a value `CapacityLimitSetting` refuses raises ValueError."""
        self._capacity_limits.set(changes)
        self._wake()

    def settings(self) -> dict[str, Any]:
        with self._log.holding():
            return admin_settings(
                self._toggle,
                self._harness,
                self._quiet_hours,
                self._session_caps,
                self._capacity_limits,
                self._full_accounts,
            )

    def served_status(self) -> dict[str, Any]:
        """The worker's last status, none before it has sampled, over the settings as the store holds them now, all read
        over one connection."""
        with self._log.holding(status=True):
            return self._served(self._log.scheduler_status())

    def _served(self, reported: dict[str, Any]) -> dict[str, Any]:
        harness = self._harness.get()
        body = {
            "sampledAt": None,
            "dimensions": [],
            **reported,
            "enabled": self._toggle.get(),
            "harness": harness,
            "fullAccounts": self._full_accounts.get(),
            "quietHours": self._quiet_hours.state(),
            **self._session_cap_over(reported, harness),
        }
        if limits := self._limits_over(reported):
            body["capacityLimits"] = limits
            body["dimensions"] = [
                {**row, "limit": limits[row["name"]]["limit"]} if row.get("name") in limits else row
                for row in body["dimensions"]
            ]
        return body

    def _limits_over(self, kept: dict[str, Any]) -> dict[str, Any]:
        """The worker's `capacityLimits` with the stored overrides applied; nothing before it has reported any."""
        reported = kept.get("capacityLimits")
        if not isinstance(reported, dict):
            return {}
        limits = {}
        for name, row in reported.items():
            override = self._capacity_limits.get(name)
            limits[name] = {**row, **served(row["configLimit"], override)}
        return limits

    def _session_cap_over(self, kept: dict[str, Any], harness: str) -> dict[str, Any]:
        """The worker's `sessionCap` and sessions limit with the stored override applied, for the harness it reported on;
        nothing before it has reported one, or when the harness has since changed (the worker's next push follows)."""
        cap = kept.get("sessionCap")
        if not isinstance(cap, dict) or cap.get("harness") != harness:
            return {}
        override = self._session_caps.get(harness)
        limit = cap["configLimit"] if override is None else override
        served = {**cap, "limit": float(limit), "source": LimitSource.CONFIG if override is None else LimitSource.ADMIN}
        dimensions = [
            {**row, "limit": served["limit"]} if row.get("name") == Dimension.SESSIONS else row
            for row in kept.get("dimensions", [])
        ]
        return {"sessionCap": served, "dimensions": dimensions}

    status = served_status

    def _wake(self) -> None:
        try:
            kept.keep(self._state, WAKE, {"at": time.time()})
        except Exception:  # the setting is kept; the worker's next tick picks it up
            logger.warning("scheduler: the worker was not woken", exc_info=True)
