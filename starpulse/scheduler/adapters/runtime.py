"""The scheduler's runtime: its switch, its capacity sampler and its dispatch loop, wired to the board and the harness events.

`build` assembles them from the `[scheduler]` policy; `Runtime.status` is what `GET /api/v1/admin` answers and the
capacity strip draws. The loop (`loop.Loop`) admits, starts and settles; the sampler's crossings and the switch turning
on wake it.
"""

import logging
import time
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass, replace
from typing import Any

from starpulse.board.model.board_feed import BoardFeed
from starpulse.contracts.sessions.account_pick import AccountRule, OutOfUsage
from starpulse.contracts.sessions.harness import ROOM_ALERTED
from starpulse.contracts.values.store_values import Dimension
from starpulse.event_log.log.event_log import EventLog
from starpulse.event_log.state.bucket import Bucket
from starpulse.harness.model.harness import HARNESS
from starpulse.scheduler.adapters.loop import GATE_HISTORY_SERVED, Loop
from starpulse.scheduler.adapters.run_metrics import RunMetrics
from starpulse.scheduler.model.account_pick import AccountPickSetting
from starpulse.scheduler.model.capacity_limits import NAMES, CapacityLimitSetting
from starpulse.scheduler.model.config import Scheduler
from starpulse.scheduler.model.full_accounts import FullAccountsSetting
from starpulse.scheduler.model.harness_setting import HarnessSetting
from starpulse.scheduler.model.inputs import review_points, sessions_held
from starpulse.scheduler.model.quiet_hours import QuietHoursSetting
from starpulse.scheduler.model.sampler import Crossing, Reading, Sampler
from starpulse.scheduler.model.session_caps import SessionCapSetting
from starpulse.scheduler.model.settings import admin_settings
from starpulse.scheduler.model.state import SchedulerState
from starpulse.scheduler.model.toggle import Toggle

logger = logging.getLogger(__name__)


@dataclass
class Runtime:
    toggle: Toggle
    sampler: Sampler
    quiet_hours: QuietHoursSetting
    harness: HarnessSetting
    policy: Scheduler
    session_caps: SessionCapSetting
    capacity_limits: CapacityLimitSetting
    full_accounts: FullAccountsSetting
    account_pick: AccountPickSetting
    loop: Loop | None = None
    _push_status: Callable[[], None] | None = None
    _served: dict[str, Any] | None = None
    #: Brackets one `status`, so its dozen reads of the board's open tasks share one build (`BoardFeed.one_read`).
    reading: Callable[[], AbstractContextManager[None]] = nullcontext

    def set_enabled(self, value: bool) -> None:
        """Set the switch; turning it on wakes the loop, which admits what capacity allows without waiting for an event."""
        self.toggle.set(value)
        if value and self.loop is not None:
            self.loop.wake()
        self.push_status()

    def set_window(self, raw: object) -> None:
        """Keep the window (None clears it); anything but a window raises ValueError. The loop wakes, since a window
        that no longer covers now may let a task in."""
        self.quiet_hours.set(raw)
        if self.loop is not None:
            self.loop.wake()
        self.push_status()

    def set_harness(self, raw: object) -> None:
        """Keep the harness the loop starts on; a bad name raises ValueError. Wakes the loop so the next pick follows."""
        self.harness.set(raw)
        if self.loop is not None:
            self.loop.wake()
        self.push_status()

    def set_session_cap(self, raw: object) -> None:
        """Keep the selected harness's session cap (None clears it, back to `starpulse.toml`); a value that is not a whole
        number above zero raises ValueError. The loop wakes, since a higher cap may let a task in."""
        self.session_caps.set(self.harness.get(), raw)
        if self.loop is not None:
            self.loop.wake()
        self.push_status()

    def set_account_pick(
        self,
        rule: AccountRule | None = None,
        high_water_percent: int | None = None,
        target: str | None = None,
        out_of_usage: OutOfUsage | None = None,
    ) -> None:
        """Keep which account takes the next session. The loop wakes, since a refused start may now have an account."""
        self.account_pick.set(rule, high_water_percent, target, out_of_usage)
        if self.loop is not None:
            self.loop.wake()
        self.push_status()

    def set_full_accounts(self, value: bool) -> None:
        """Keep whether Claude sessions may start on an account at its cap. The loop wakes, since the gate that held it may lift."""
        self.full_accounts.set(value)
        if self.loop is not None:
            self.loop.wake()
        self.push_status()

    def set_limits(self, changes: Mapping[str, object]) -> None:
        """Keep the cpu and memory limits `changes` names (None clears one, back to `starpulse.toml`); a value that is not a
        percent above 0 and at most 100 raises ValueError. The loop wakes, since a higher limit may let a task in."""
        self.capacity_limits.set(changes)
        if self.loop is not None:
            self.loop.wake()
        self.push_status()

    def status(self) -> dict[str, Any]:
        """Whether admission is on, which harness it starts on, when capacity was last sampled, and each dimension.

        With a dispatch loop it also lists the sessions in flight, the next pick, per-harness session use and any
        credit pauses; without one those keys are absent.
        """
        with self.reading(), self.loop.reads_held() if self.loop is not None else nullcontext():
            return self._status()

    def _status(self) -> dict[str, Any]:
        readings, at = self.sampler.readings()
        selected = self.harness.get()
        by = self.loop.sessions_by_harness() if self.loop is not None else {}  # one pass: it reads every open task
        # what a refusal judges; with no sample read there is no dimension to judge, and `loop.readings` would sample one
        gate = {r.name: r for r in self.loop.readings(selected)} if self.loop is not None and readings else {}
        dimensions = []
        for reading in readings:
            use, limit = gate.get(reading.name, reading).use, reading.limit
            if reading.name == Dimension.SESSIONS:
                limit = self.policy.session_limit(selected)
                # running sessions only: what admission judges also holds a slot for each waiting start
                use = by[selected]["use"] if self.loop is not None else use
            dimensions.append({"name": reading.name, "use": use, "limit": limit})
        body: dict[str, Any] = {
            "enabled": self.toggle.get(),
            "harness": selected,
            "fullAccounts": self.full_accounts.get(),
            "quietHours": self.quiet_hours.state(),
            "sessionCap": self.policy.session_cap(selected),
            "capacityLimits": {name: self.policy.capacity_limit(name) for name in NAMES},
            "sampledAt": at,
            "dimensions": dimensions,
        }
        if self.loop is not None:
            body["inFlight"] = self.loop.in_flight()
            body["next"], body["blockedBy"] = self.loop.outlook()
            body["launching"] = self.loop.launching()
            body["sessionsByHarness"] = by
            body["gateHistory"] = self.loop.gate_history(GATE_HISTORY_SERVED)
            body["needsOperator"] = self.loop.needs_operator()
            if pauses := self.loop.pauses():
                body["pauses"] = pauses
        return body

    def settings(self) -> dict[str, Any]:
        return admin_settings(
            self.toggle, self.harness, self.quiet_hours, self.session_caps, self.capacity_limits, self.full_accounts
        )

    def served_status(self) -> dict[str, Any]:
        """The status the last push computed, which every change to what it shows pushes again: a `GET` reads it
        rather than deciding the next pick over the board for each request. Computed now before any push."""
        return self._served if self._served is not None else self.status()

    def push_status(self) -> None:
        """Tell the page stream the status now, when a `wire_status` publisher is bound."""
        if self._push_status is not None:
            self._push_status()

    def wire_status(self, publish: Callable[[str, dict[str, Any]], None]) -> None:
        """Push `status()` as an `scheduler` feed event after each sample, switch change and loop tick, a raising one included."""

        def push() -> None:
            self._served = self.status()
            publish("scheduler", self._served)

        self._push_status = push
        sample = self.sampler.sample

        def sampled() -> None:
            sample()
            push()

        self.sampler.sample = sampled  # type: ignore[method-assign]
        if self.loop is not None:
            tick = self.loop.tick

            def ticked(*args: Any, **kwargs: Any) -> list[str]:
                try:
                    return tick(*args, **kwargs)
                finally:  # a tick that raised still saw the board change that woke it
                    push()

            self.loop.tick = ticked  # type: ignore[method-assign]


def log_crossing(crossing: Crossing) -> None:
    state = "full" if crossing.full else "free"
    logger.info("StarPulse scheduler: %s is %s (%s of %s)", crossing.dimension, state, crossing.use, crossing.limit)


def build(
    policy: Scheduler,
    log: EventLog,
    state: Bucket,
    feed: BoardFeed,
    probe: Callable[[], Mapping[Any, float]],
    on_crossing: Callable[[Crossing], object] = log_crossing,
    clock: Callable[[], float] = time.time,
    *,
    start: Callable[..., str] | None = None,
    merged: Callable[[Mapping[str, Any]], bool] = lambda agent: False,
    lane: str = "",
    transcript: Callable[[str], float | None] = lambda session: None,
    end: Callable[[str], None] = lambda task: None,
    room: Callable[[], bool] = lambda: True,
    opens: Callable[[], str] | None = None,
) -> Runtime:
    """The switch kept in `log`'s store and a sampler of `policy`'s limits over `feed` and what `probe` reads of the host;
    what a restart restores is kept in `state` (`SchedulerState`).

    With `start` it also builds the dispatch loop over it, admitting from `lane` and observing each run on `/metrics`
    beside the switch; a capacity crossing then wakes it. Without it there is only the switch and the sampler.
    """
    loop: Loop | None = None

    def crossed(crossing: Crossing) -> None:
        if loop is not None and crossing.dimension == Dimension.SESSIONS:
            selected = loop.selected_harness()  # the count the card shows, not the all-harness total
            row = loop.sessions_by_harness().get(selected, {"use": 0.0, "limit": policy.session_limit(selected)})
            crossing = replace(crossing, use=row["use"], limit=row["limit"], full=row["use"] >= row["limit"])
        on_crossing(crossing)
        if loop is not None:
            loop.wake()

    session_caps = SessionCapSetting(log)
    capacity_limits = CapacityLimitSetting(log)
    policy = policy.with_overrides(session_caps.get, capacity_limits.get)
    kept = SchedulerState(state)

    def remember_sample(readings: list[Reading], at: float) -> None:
        kept.save_sample([{"name": r.name, "use": r.use, "limit": r.limit} for r in readings], at)

    sampler = Sampler(
        policy.effective_limits,
        probe,
        sessions=lambda: sessions_held(
            feed.scheduled_tasks(), feed.roles.working, feed.ended_in(HARNESS.name, feed.roles.working)
        ),
        review=lambda: review_points(feed.scheduled_tasks(), policy.reviewed_lane(feed.roles)),
        on_crossing=crossed,
        clock=clock,
        remember=remember_sample,
        hold=feed.one_read,
    )
    if saved := kept.sample():
        try:
            rows, at = saved
            sampler.restore([Reading(str(row["name"]), float(row["use"]), float(row["limit"])) for row in rows], at)
        except KeyError, TypeError, ValueError:
            pass  # a malformed row is a missing sample; the first live pass is the baseline
    toggle = Toggle(log)
    quiet_hours = QuietHoursSetting(log)
    harness = HarnessSetting(log)
    full_accounts = FullAccountsSetting(log)
    if start is not None:
        opening = opens or harness.get
        loop = Loop(
            feed=feed,
            policy=policy,
            toggle=toggle,
            sampler=sampler,
            runs=RunMetrics(),
            start=start,
            lane=lane,
            merged=merged,
            clock=clock,
            quiet_hours=quiet_hours.get,
            log=log,
            state=state,
            harness=harness,
            transcript=transcript,
            end=end,
            opens=opening,
            # the account-room alert may not speak for the harness a pick opens on
            room=lambda: opening() != ROOM_ALERTED or full_accounts.get() or room(),
        )
    return Runtime(
        toggle,
        sampler,
        quiet_hours,
        harness,
        policy,
        session_caps,
        capacity_limits,
        full_accounts,
        AccountPickSetting(log),
        loop,
        reading=feed.one_read,
    )
