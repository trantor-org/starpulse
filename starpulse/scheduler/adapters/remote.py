"""The scheduler's seam with `serve`: the status out and the wakes across through the `state` bucket (`kept`), the settings
through the event log's store.

The scheduler worker (`starpulse worker scheduler`) runs the sampler and the dispatch loop; `serve` keeps the page and the
`/api/v1/admin` route. Both read the operator's settings (the switch, the harness, quiet hours) from the one store, so
`serve` writes them directly and only has to wake the worker:

- the worker keeps the status it computes under the `STATUS` key; `serve` republishes it to its feed
  (`follow_status`) at each change of the key, so the page strip keeps drawing it. A status whose only news is a
  new sample (`sampledAt`, cpu and memory use) is kept at most every `SAMPLE_KEPT_S`;
- a setting `serve` writes through `Remote` is announced by writing the `WAKE` key, which the worker turns into
  a loop wake and a fresh status (`follow_wakes`);
- `Remote.served_status` is the worker's last status with the three settings read from the store now, so a `PUT` answers
  with its own change before the worker has ticked.
"""

import logging
import threading
import time
from collections.abc import Callable, Mapping
from typing import Any

from starpulse.board.model.board_feed import BoardFeed
from starpulse.event_log import kept, start_requests
from starpulse.event_log.bucket import Bucket
from starpulse.event_log.event_log import EventLog
from starpulse.event_log.wake import StopEvent
from starpulse.scheduler.model.capacity_limits import NAMES, CapacityLimitSetting
from starpulse.scheduler.model.config import served
from starpulse.scheduler.model.full_accounts import FullAccountsSetting
from starpulse.scheduler.model.harness_setting import HarnessSetting
from starpulse.scheduler.model.quiet_hours import QuietHoursSetting
from starpulse.scheduler.model.session_caps import SessionCapSetting
from starpulse.scheduler.model.settings import WAKE, admin_settings
from starpulse.scheduler.model.toggle import Toggle

logger = logging.getLogger(__name__)

STATUS = "scheduler.status"
#: Seconds a new sample alone waits before it is kept: each kept status rewrites two large rows of the store.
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
    state: Bucket,
    feed: BoardFeed,
    *,
    clock: Callable[[], float] = time.monotonic,
    after: Callable[[float, Callable[[], None]], Callable[[], None]] = _after,
    stop: StopEvent | None = None,
) -> Callable[[str, dict[str, Any]], None]:
    """`wire_status`'s publisher for the worker: `status` goes to the worker's feed and is kept in the bucket; a `stop`
    cancels the trailing timer, which would keep it after the worker stopped."""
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
            kept.keep(state, STATUS, latest)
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


def _kept(state: Bucket) -> dict[str, Any]:
    try:
        status = kept.load(state, STATUS)
    except Exception:
        logger.warning("scheduler: the status was not read", exc_info=True)
        return {}
    return status if isinstance(status, dict) else {}


def follow_status(state: Bucket, feed: BoardFeed, stop: StopEvent) -> None:
    """Publish the worker's kept status to `feed` now, and each one it announces after, until `stop`."""

    def apply() -> None:
        if status := _kept(state):
            feed.publish("scheduler", status)

    kept.follow(state, STATUS, apply, stop)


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
        self._followed: dict[str, Any] | None = None  # the status `follow` last read, None until it has read one
        self._toggle = Toggle(log)
        self._quiet_hours = QuietHoursSetting(log)
        self._harness = HarnessSetting(log, can_start, declared)
        self._session_caps = SessionCapSetting(log)
        self._capacity_limits = CapacityLimitSetting(log)
        self._full_accounts = FullAccountsSetting(log)

    def set_enabled(self, value: bool) -> None:
        self._toggle.set(value)
        self._wake()

    def set_quiet_hours(self, raw: object) -> None:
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

    def follow(self, stop: StopEvent) -> None:
        """Keep the worker's status as the bucket announces it until `stop`, so a read of it asks the bucket nothing."""

        def apply() -> None:
            status = kept.load(self._state, STATUS)
            self._followed = status if isinstance(status, dict) else {}

        kept.follow(self._state, STATUS, apply, stop)

    def served_status(self) -> dict[str, Any]:
        """The worker's last status, none before it has sampled, over the settings as the store holds them now, all read
        over one connection. Read from the bucket until `follow` has read it."""
        reported = self._followed if self._followed is not None else _kept(self._state)
        with self._log.holding():
            return self._served(reported)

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
        served = {**cap, "limit": float(limit), "source": "starpulse.toml" if override is None else "admin"}
        dimensions = [
            {**row, "limit": served["limit"]} if row.get("name") == "sessions" else row
            for row in kept.get("dimensions", [])
        ]
        return {"sessionCap": served, "dimensions": dimensions}

    status = served_status

    def _wake(self) -> None:
        try:
            kept.keep(self._state, WAKE, {"at": time.time()})
        except Exception:  # the setting is kept; the worker's next tick picks it up
            logger.warning("scheduler: the worker was not woken", exc_info=True)
