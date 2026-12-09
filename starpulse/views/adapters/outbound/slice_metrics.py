"""The Slice Health series, `starpulse_slice_settled_total{profile,kind,size,one_session}` and the histograms
`starpulse_slice_steps` and `starpulse_slice_wte` by `profile`, `kind` and `size`. A task is counted once, at its first
settle (its first lane change into a settled lane) with what it had spent by then, and never revised. Nothing settled
before the follower first started is counted. The `signal-folds` worker follows the lane stream, keeps what it counted
by task in the log, so a restart counts it again into the same totals and never twice, and keeps the exposition there;
the Page API relays it on `/metrics`. A task id is never a label."""

from collections.abc import Callable, Collection, Mapping
from typing import Any

from prometheus_client import CollectorRegistry, Counter, Histogram, generate_latest
from sqlalchemy.exc import OperationalError

from starpulse.event_log import lane_events
from starpulse.event_log.event_log import Entry, EventLog
from starpulse.event_log.kept_text import kept_text
from starpulse.event_log.wake import StopEvent
from starpulse.flow_metrics.adapters.outbound.history import HistoryStore

__all__ = ["CURSOR", "SEEN", "STATE", "SliceMetrics", "metrics_of"]

STATE = "slice_metrics.exposition"
SEEN = "slice_metrics.observed"
CURSOR = "slice-metrics"

_LABELS = ["profile", "kind", "size"]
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
    ) -> None:
        self._events, self._history, self._titled = events, history, titled
        self._settled_lanes = frozenset(settled_lanes)
        self._registry = CollectorRegistry()
        self._settled = Counter(
            "starpulse_slice_settled_total",
            "Tasks at their first settle, by whether one session did them",
            [*_LABELS, "one_session"],
            registry=self._registry,
        )
        self._steps = Histogram(
            "starpulse_slice_steps",
            "Agent steps each task had spent at its first settle",
            _LABELS,
            buckets=_STEP_BUCKETS,
            registry=self._registry,
        )
        self._wte = Histogram(
            "starpulse_slice_wte",
            "Weighted tokens each task had spent at its first settle",
            _LABELS,
            buckets=_WTE_BUCKETS,
            registry=self._registry,
        )
        observed = events.state(SEEN)[1] or {}
        self._seen = set(observed)
        for record in observed.values():
            self._count(*record)
        after = events.checkpoints.load(CURSOR)[0]
        if after is None:  # first start: no backfill
            after = events.last(lane_events.STREAM) or 0
        self._tail = events.tail(lane_events.STREAM, after=after)
        self._keep()

    def catch_up(self) -> None:
        """Count every settle the log holds past what was read, then return."""
        self._tail.catch_up(self._handle)
        self._keep()

    def follow(self, stop: StopEvent) -> None:
        """Count each settle as it is appended, until `stop` is set."""
        self._tail.run(self._handle, stop, transient=(OperationalError,), after_batch=self._keep)

    def _handle(self, entry: Entry) -> None:
        task, lane, at = entry.fields["task"], entry.fields["lane"], entry.fields["time"]
        if lane not in self._settled_lanes or task in self._seen:
            return
        if any(move["to"] in self._settled_lanes and move["at"] < at for move in self._history.lane_path(task)):
            return
        stays = self._history.stays([task], "board")[task]
        spends = [stay["spend"] for stay in stays if stay["enteredAt"] < at and stay["spend"]]
        if not spends:
            return
        main = max(spends[0], key=lambda pair: pair["steps"])
        facts = self._titled({task}).get(task, {})
        pins = self._history.sessions([task]).get(task, [])
        record = (
            main["model"].removeprefix("claude-") + (f"-{main['effort']}" if main["effort"] else ""),
            facts.get("kind") or "(none)",
            str(facts.get("size") or ""),
            "true" if sum(pin["pinned_at"] <= at for pin in pins) == 1 else "false",
            sum(pair["steps"] for spend in spends for pair in spend),
            sum(pair["wte"] for spend in spends for pair in spend),
        )
        self._events.put_state_entry(SEEN, task, record)  # kept before counted: a failed write counts nothing
        self._seen.add(task)
        self._count(*record)

    def _count(self, profile: str, kind: str, size: str, one_session: str, steps: int, wte: float) -> None:
        for value in ("true", "false"):  # both from 0: `increase` misses the value a series appears with
            self._settled.labels(profile, kind, size, value)
        self._settled.labels(profile, kind, size, one_session).inc()
        self._steps.labels(profile, kind, size).observe(steps)
        self._wte.labels(profile, kind, size).observe(wte)

    def _keep(self) -> None:
        self._events.checkpoints.save(CURSOR, self._tail.cursor or 0)
        self._events.put_state(STATE, generate_latest(self._registry).decode())


def metrics_of(log: EventLog) -> Callable[[], str]:
    """The exposition the `signal-folds` worker last kept; empty before it kept one."""
    return kept_text(log, STATE)
