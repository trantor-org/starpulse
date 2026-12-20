"""The Slice Health series, `starpulse_slice_settled_total{profile,kind,size,one_session}` and the histograms
`starpulse_slice_steps` and `starpulse_slice_wte` by `profile`, `kind` and `size`. A task is counted once, at its first
settle (its first lane change into a settled lane) with what it had spent by then, and never revised. Nothing settled
before the follower first started is counted. Each task with a norm also counts into `starpulse_slice_norm_ratio` (its WTE over its norm, by the same labels) and is
kept for the per-task gauges (`slice_outliers`); each task of a size with a goal counts into `starpulse_slice_goal_ratio`
(its WTE over that goal, by `size`). An overcounted task or a task with no spend report adds to none of them. The `signal-folds` worker follows the lane stream; under `serve`
prometheus_client keeps the series in multiprocess mode, so the Page API serves them on `/metrics`. The totals live in the process, so a restart starts them at zero and
counts a task once more only if it settles again. No series of the histograms and the counter has a task id label; the per-task gauges (`slice_outliers`) do."""

from collections import defaultdict
from collections.abc import Callable, Collection, Mapping
from typing import Any

from prometheus_client import CollectorRegistry, Counter, Histogram
from sqlalchemy.exc import OperationalError

from starpulse.event_log import lane_events, readers
from starpulse.event_log.bucket import Bucket
from starpulse.event_log.event_log import Entry, EventLog
from starpulse.event_log.wake import StopEvent
from starpulse.history.adapters.outbound.history import HistoryStore
from starpulse.history.model.spend import Weight
from starpulse.views.adapters.outbound import slice_outliers

__all__ = ["SliceMetrics"]

_LABELS = ["profile", "kind", "size"]
# the store keeps a move's time to the microsecond, so it reads back up to that far from the entry's
_STORE_PRECISION_S = 1e-6
_NORM_BUCKETS = (1, 1.5, 2, 3, 5, 10)
_GOAL_BUCKETS = (0.25, 0.5, 0.75, 1, 1.25, 1.5, 2, 3, 5)
_STEP_BUCKETS = (5, 10, 15, 25, 40, 55, 70, 90, 120, 170, 250, 400, 600, 1_000, 2_000, 5_000, 10_000)
# weighted tokens
_WTE_BUCKETS = (2.5e4, 5e4, 1e5, 2e5, 3e5, 5e5, 7.5e5, 1e6, 1.5e6, 2e6, 3e6, 5e6, 7.5e6, 1e7, 1.5e7, 2e7, 3e7, 5e7, 1e8)


class SliceMetrics:
    def __init__(
        self,
        events: EventLog,
        history: HistoryStore,
        titled: Callable[[Collection[str]], Mapping[str, Mapping[str, Any]]],
        settled_lanes: Collection[str],
        *,
        weigh: Callable[[str, float], Weight | None],
        state: Bucket,
        goals: Mapping[int, float],
    ) -> None:
        self._events, self._history, self._titled = events, history, titled
        self._weigh, self._state, self._goals = weigh, state, goals
        self._settled_lanes = frozenset(settled_lanes)
        self.registry = CollectorRegistry()
        self._settled = Counter(
            "starpulse_slice_settled_total",
            "Tasks at their first settle, by whether one session did them",
            [*_LABELS, "one_session"],
            registry=self.registry,
        )
        self._steps = Histogram(
            "starpulse_slice_steps",
            "Agent steps each task had spent at its first settle",
            _LABELS,
            buckets=_STEP_BUCKETS,
            registry=self.registry,
        )
        self._wte = Histogram(
            "starpulse_slice_wte",
            "Weighted tokens each task had spent at its first settle",
            _LABELS,
            buckets=_WTE_BUCKETS,
            registry=self.registry,
        )
        self._norm = Histogram(
            "starpulse_slice_norm_ratio",
            "Weighted tokens each task with a norm had spent at its first settle, over that norm",
            _LABELS,
            buckets=_NORM_BUCKETS,
            registry=self.registry,
        )
        self._goal = Histogram(
            "starpulse_slice_goal_ratio",
            "Weighted tokens each task of a size with a goal had spent at its first settle, over that goal",
            ["size"],
            buckets=_GOAL_BUCKETS,
            registry=self.registry,
        )
        self._seen: set[str] = set()
        self._reader = events.read(readers.SLICE_METRICS, [lane_events.STREAM])

    def catch_up(self) -> None:
        """Count every settle the log holds past what was read, then return."""
        self._reader.catch_up(self._handle)

    def follow(self, stop: StopEvent) -> None:
        """Count each settle as it is appended, until `stop` is set."""
        self._reader.run(self._handle, stop, transient=(OperationalError,))

    def _handle(self, entry: Entry) -> None:
        task, lane, at = entry.fields["task"], entry.fields["lane"], entry.fields["time"]
        if lane not in self._settled_lanes or task in self._seen:
            return
        before = at - _STORE_PRECISION_S
        if any(move["to"] in self._settled_lanes and move["at"] < before for move in self._history.lane_path(task)):
            return
        stays = self._history.stays([task], "board")[task]
        spends = [stay["spend"] for stay in stays if stay["enteredAt"] < before and stay["spend"]]
        if not spends:
            return
        weighed: defaultdict[tuple[str, str], float] = defaultdict(float)
        for pair in (pair for spend in spends for pair in spend):
            weighed[pair["model"], pair["effort"]] += pair["wte"]
        model, effort = max(weighed, key=weighed.__getitem__)
        facts = self._titled({task}).get(task, {})
        pins = self._history.sessions([task]).get(task, [])
        record = (
            model.removeprefix("claude-") + (f"-{effort}" if effort else ""),
            facts.get("kind") or "(none)",
            str(facts.get("size") or ""),
            "true" if sum(pin["pinned_at"] <= at for pin in pins) == 1 else "false",
            sum(pair["steps"] for spend in spends for pair in spend),
            sum(pair["wte"] for spend in spends for pair in spend),
        )
        self._seen.add(task)
        self._count(*record)
        self._weighed(task, at, record[:3], facts)

    def _count(self, profile: str, kind: str, size: str, one_session: str, steps: int, wte: float) -> None:
        for value in ("true", "false"):  # both from 0: `increase` misses the value a series appears with
            self._settled.labels(profile, kind, size, value)
        self._settled.labels(profile, kind, size, one_session).inc()
        self._steps.labels(profile, kind, size).observe(steps)
        self._wte.labels(profile, kind, size).observe(wte)

    def _weighed(self, task: str, at: float, cell: tuple[str, str, str], facts: Mapping[str, Any]) -> None:
        weight = self._weigh(task, at - _STORE_PRECISION_S)  # spend of stays entered before the settle's
        if weight is None or weight.overcounted:
            return
        profile, kind, size = cell
        if weight.norm_wte:
            ratio = weight.wte / weight.norm_wte
            self._norm.labels(*cell).observe(ratio)
            slice_outliers.keep(
                self._state,
                task,
                {
                    "at": at,
                    "title": str(facts.get("title") or ""),
                    "kind": kind,
                    "size": size,
                    "profile": profile,
                    "ratio": ratio,
                    "wte": weight.wte,
                    "steps": weight.steps,
                    "steps_ratio": weight.steps_median and weight.steps / weight.steps_median,
                    "wps_ratio": weight.wte_per_step_median
                    and weight.steps
                    and weight.wte / weight.steps / weight.wte_per_step_median,
                },
            )
            slice_outliers.forget_before(self._state, at - slice_outliers.WINDOW_S)
        if goal := self._goals.get(int(size) if size.isdigit() else 0):
            self._goal.labels(size).observe(weight.wte / goal)
