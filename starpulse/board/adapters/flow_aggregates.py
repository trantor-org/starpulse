"""The flow aggregates Grafana draws, counted as each entry is appended and carried on across a worker replacement.

`starpulse_tasks_done_total{type}` counts the lane entries into the done lane, `starpulse_tasks_done_demand_failure_total` those
of a task labelled `demand-failure` as it is counted, `starpulse_machine_transitions_total`
the moves along each transition a machine declares (the board's lanes and every other machine's events), and
`starpulse_task_lane_duration_seconds` and `starpulse_job_run_duration_seconds` the seconds a task stayed in a lane and a
run took from its first event to its machine's final state. `starpulse_task_phase_seconds` is the In Progress seconds of
each task reaching done, per phase, its series for recently used models made at 0 at start, and
`starpulse_task_phase_time_seconds` those seconds split by `time`: `silent`
while its session's records left a silence (`session_activity.quiet`) with no job of it running in the background, else
`working`. A task whose silences were not all kept observes no split. The silent time its pull request had no verdict on
its checks is the phase `ci_wait`, never a work phase's, and the rest of the time from a failed check to the next push
the phase `red_checks`. The jobs' intervals, from a settle that lists one
running to the session's next settle, end or replacement, are kept in the `state` bucket until the task is done.
`starpulse_task_budget_total` counts each task at the move that first takes it from the working lane to review or done,
`within` or `over` its kind and size's time budget by its working-lane seconds till then less that CI wait, or `none`
for a cell with no budget.
`starpulse_task_step_seconds` is the seconds of the `qa` and `deliver` phases per state of the phase's machine, and
`starpulse_task_lens_seconds` those each qa lens ran, from its own start to its own end.
`starpulse_task_attention_total{step}` counts each entry into the attention lane by the delivery step the task was in:
`review` from the review lane, `machine:state` of `DELIVERY_MACHINES` from the working lane, else `(none)`.
`starpulse_task_reached_total{flow,state}` counts, as a task reaches done, each delivery state it reached.
`starpulse_in_progress_idle_seconds{event}` is the seconds of each silence over
`GAP_S` in a stay that ended in Review, charged to the event before it (`CLAIMED` for the claim), and
`starpulse_in_progress_review_seconds_total` those stays' seconds; a replaced worker drops the stays it had open.
`starpulse_harness_active_no_event_seconds` is the seconds
since the last lane move, work event or OTel record of the longest silent working task whose harness reads `active` or
whose holder a running shell keeps busy; it ages with no entry, so the log keeps the last activity and `no_event_exposition` counts it
at scrape. The `contexts` worker runs `start` and serves the counters (`event_log.metrics.series`); it keeps the
last activity in the `state` bucket, and `metrics_of` draws that gauge from it. A replacement worker's counts start
at 0, and its durable readers take the entries appended while none ran.
"""

import logging
import math
import threading
import time
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from itertools import product
from typing import Any, get_args

from prometheus_client import Counter, Histogram
from sqlalchemy.exc import OperationalError

from starpulse.board.adapters.holder_idle import waiting
from starpulse.contracts.tasks.classification import CI_WAIT, RED_CHECKS, TIMED_PHASES, Size
from starpulse.contracts.values.task_values import EffortLevel
from starpulse.event_log.log import events, lane_events
from starpulse.event_log.log.event_log import Entry, EventLog
from starpulse.event_log.metrics import series
from starpulse.event_log.outbox.stream import Unavailable
from starpulse.event_log.readers import readers
from starpulse.event_log.sessions import activity as session_activity
from starpulse.event_log.sessions import tasks as session_tasks
from starpulse.event_log.state import kept
from starpulse.event_log.state.bucket import Bucket
from starpulse.event_log.store.task_lists import TaskLists
from starpulse.event_log.wakes.wake import StopEvent
from starpulse.machine_engine.model.state_roles import ATTENTION, REVIEW, WAITING, WORKING
from starpulse.machine_engine.model.transitions import Table, tables

logger = logging.getLogger(__name__)

BOARD = "board"
#: A done task's labels, its seconds per phase, the silent ones of each (None when not known), per (phase, step) and per qa lens.
PhaseTime = tuple[
    dict[str, str], dict[str, float], dict[str, float] | None, dict[tuple[str, str], float], dict[str, float]
]
#: The key of the `state` bucket keeping the last activity `active` reads, for the no-event gauge.
ACTIVE = "flows.active"
#: The map of the `state` bucket keeping each task's background job intervals, as `[from, to]`, `to` null while one runs.
BACKGROUND = "flows.background"
DONE_METRIC = "starpulse_tasks_done_total"
DONE_HELP = "Lane entries into the done lane, per task type; a type outside the task type enum counts as other."
DEMAND_FAILURE_METRIC = "starpulse_tasks_done_demand_failure_total"
DEMAND_FAILURE_HELP = "Lane entries into the done lane of a task labelled demand-failure."
#: The label of a task that repairs or verifies a delivery that was not right first time.
DEMAND_FAILURE_LABEL = "demand-failure"
TRANSITIONS_METRIC = "starpulse_machine_transitions_total"
TRANSITIONS_HELP = "Moves along a transition a machine declares, per machine, source state and target state."
LANE_SECONDS_METRIC = "starpulse_task_lane_duration_seconds"
LANE_SECONDS_HELP = "Seconds a task stayed in a lane, observed when it left, per lane."
START_SECONDS_METRIC = "starpulse_task_time_to_start_seconds"
START_SECONDS_HELP = (
    "Seconds from a task's creation to its first entry into the working lane, by whether it held the waiting lane "
    "before that entry and depends on a task."
)
JOB_SECONDS_METRIC = "starpulse_job_run_duration_seconds"
JOB_SECONDS_HELP = (
    "Seconds from a job's first event to its machine's final state, per machine; a job is an instance keyed by a run."
)
PHASE_SECONDS_METRIC = "starpulse_task_phase_seconds"
PHASE_SECONDS_HELP = (
    "In Progress seconds of a task per phase, observed when it reaches done, by size, effort and model; ci_wait is the "
    "time its stopped session waited on its pull request's checks, red_checks the rest of the time from a failed check to "
    "the next push."
)
PHASE_TIME_METRIC = "starpulse_task_phase_time_seconds"
PHASE_TIME_HELP = (
    "The seconds of starpulse_task_phase_seconds split by time: working while the holder's session sent records or ran "
    "a tool call or background job, else silent."
)
#: The task labels of the phase seconds; `phase_time` also answers the `kind` their split by time carries.
_PHASE_LABELS = ("size", "effort", "model")
#: A model's phase series are made at 0 while a session it ran was bound this many seconds ago or less.
_SEEDED_S = 30 * 24 * 3600
#: The efforts of those series: `xhigh` and `max` are too rare to be worth their samples.
_SEEDED_EFFORTS = (EffortLevel.LOW, EffortLevel.MEDIUM, EffortLevel.HIGH)
BUDGET_METRIC = "starpulse_task_budget_total"
BUDGET_HELP = (
    "Tasks first leaving the working lane for review or done, by kind, size and budget: within or over the cell's time "
    "budget by their working-lane seconds till then less CI wait, or none for a cell with no budget."
)
STEP_SECONDS_METRIC = "starpulse_task_step_seconds"
STEP_SECONDS_HELP = (
    "In Progress seconds of a task per step of its qa and deliver phases, the states of each phase's machine, "
    "observed when it reaches done."
)
LENS_SECONDS_METRIC = "starpulse_task_lens_seconds"
LENS_SECONDS_HELP = (
    "Seconds each qa lens of a task ran, from its start to its own end, observed once when the task reaches done; lenses "
    "run in parallel, so they can sum to more than the qa phase."
)
IDLE_METRIC = "starpulse_in_progress_idle_seconds"
IDLE_HELP = (
    "Seconds of each silence over a minute in an In Progress stay that ended in Review, per the event before it, "
    "the tail to Review included; observed when the stay ends."
)
STAY_METRIC = "starpulse_in_progress_review_seconds_total"
STAY_HELP = "Seconds of the In Progress stays that ended in Review, counted when each ends."
NO_EVENT_METRIC = "starpulse_harness_active_no_event_seconds"
NO_EVENT_HELP = (
    "Seconds since the last lane move, work event or OTel record of the longest silent working task whose harness reads "
    "active or whose settled holder a running shell keeps busy; no series when none."
)
#: Upper bounds, in seconds, of a lane stay (a minute to a week), of a job run (a second to four hours), of a task's
#: time in one phase (a minute to four hours) and of its time to start (five minutes to two weeks).
LANE_BOUNDS_S = (60.0, 300.0, 900.0, 3600.0, 14400.0, 43200.0, 86400.0, 259200.0, 604800.0)
START_BOUNDS_S = (300, 900, 1800, 3600, 7200, 14400, 28800, 43200, 86400, 129600, 172800, 259200, 604800, 1209600)
JOB_BOUNDS_S = (1.0, 5.0, 15.0, 60.0, 300.0, 900.0, 3600.0, 14400.0)
PHASE_BOUNDS_S = (60, 120, 180, 300, 450, 600, 900, 1200, 1800, 2700, 3600, 5400, 7200, 10800, 14400)
IDLE_BOUNDS_S = (120, 300, 600, 900, 1800, 3600, 7200, 14400, 43200, 86400, 259200)
#: The machines whose events end a silence of a working task, the silence a claim begins, and the shortest one counted.
GAP_MACHINES = frozenset(
    {"harness", "in-progress", "build", "deliver", "review-fix", "qa"}  # lane-rule: machine names, no lane
)
CLAIMED = "CLAIMED"
GAP_S = session_activity.QUIET_S
#: The machines whose states are the steps of a task's delivery.
DELIVERY_MACHINES = ("deliver", "pull-request", "ci")
ATTENTION_METRIC = "starpulse_task_attention_total"
ATTENTION_HELP = "Entries into the attention lane, by the delivery step the task was in."
REACHED_METRIC = "starpulse_task_reached_total"
REACHED_HELP = "Tasks reaching done that had reached each delivery state, per machine and state."
_NO_STEP = "(none)"
#: The `type` label of a done task whose type the task type enum does not name.
OTHER_TYPE = "other"
_HARNESS = "harness"
_UNKNOWN = "unknown"
#: The `size` label values of the budget counter; a task's size outside them counts as unknown, as does a kind the owner's
#: list lacks.
_SIZES = (*map(str, get_args(Size)), _UNKNOWN)
#: The harness events at which a session's background jobs are over, unless a settle lists one still running.
_JOBS_OVER = frozenset({"SESSION_SETTLED", "SESSION_ENDED", "SESSION_DISPATCHED"})


@dataclass
class _Stay:
    """One In Progress stay: when it began, the last event and when it came, and each silence over `GAP_S` so far."""

    began: float
    at: float
    event: str = CLAIMED
    gaps: list[tuple[str, float]] = field(default_factory=list)

    def note(self, at: float, event: str) -> None:
        if at - self.at > GAP_S:
            self.gaps.append((self.event, at - self.at))
        self.at, self.event = at, event


def _valued(listed: Sequence[str], value: str, other: str) -> str:
    """`value` as a metric label: `other` when the owner's list lacks it."""
    return value if not listed or value in listed else other


class FlowAggregates:
    """Counts the lane and machine entries it is handed; `machines` are the ones that give counters, `sessions` the
    harness machines whose states only the no-event gauge reads. `moved` answers, for a task first seen, the lane it left
    for the move recorded at a time and when it had entered that lane, both None for its creation. `phase_time` answers,
    for a task that reached done at a time, its labels, its seconds per phase, the silent ones of each (None when not
    known), its seconds per (phase, step) and per qa lens, or None. `finished` answers, for the move at a time that
    first takes a task from the working lane to review or done, its kind, size and working-lane seconds, else None,
    `started`, for the move at a time that first takes a task to the working lane, whether it waited on a dependency and
    its seconds since creation, else None, and `time_budget` the seconds a kind and size are budgeted. `background` holds the job intervals kept before; a task's are
    dropped at `done` or `final`. `delivery_progress` answers, for a task's move into `attention` or `done` at a time, its
    delivery step and the delivery states it reached (`HistoryStore.delivery_progress`). The phase seconds of `models`
    are made at 0, per phase, declared size and `_SEEDED_EFFORTS`. `listed` answers the keys of the owner's `kind` or
    `type` list; with none, every value counts as itself. `task_labels` answers a task's labels."""

    def __init__(
        self,
        machines: Mapping[str, dict],
        working: str,
        done: str,
        work: Collection[str] = (),
        sessions: Mapping[str, dict] = {},
        running: Callable[[str], bool] = lambda _task: False,
        open_tasks: Callable[[], Iterable[Mapping[str, Any]]] = lambda: (),
        moved: Callable[[str, float], tuple[str | None, float | None]] = lambda _task, _at: (None, None),
        phase_time: Callable[[str, float], PhaseTime | None] = lambda _task, _at: None,
        review: str = "",
        final: str = "",
        background: Mapping[str, list] = {},
        finished: Callable[[str, float], tuple[str | None, object, float] | None] = lambda _task, _at: None,
        time_budget: Callable[[str, str], float | None] = lambda _kind, _size: None,
        attention: str = "",
        delivery_progress: Callable[[str, float], tuple[str | None, set[tuple[str, str]]]] = lambda _task, _at: (
            None,
            set(),
        ),
        models: Collection[str] = (),
        listed: Callable[[str], Sequence[str]] = lambda _field: (),
        started: Callable[[str, float], tuple[bool, float] | None] = lambda _task, _at: None,
        task_labels: Callable[[str], Collection[str]] = lambda _task: (),
    ) -> None:
        self._working, self._done, self._listed, self._work = working, done, listed, set(work)
        self._started = started
        self._task_labels = task_labels
        self._attention, self._progress = attention, delivery_progress
        self._running, self._open_tasks, self._moved = running, open_tasks, moved
        self._phase_time, self._review, self._over = phase_time, review, {done, final}
        self._background = dict(background)
        self._sessions = dict(sessions)
        self._tables: dict[str, Table] = tables({**sessions, **machines})
        self._names = [name for name in machines if name in self._tables]
        board = machines.get(BOARD, {"states": (), "transitions": ()})
        self.registry = series.registry("flow_aggregates")
        moves = Counter(TRANSITIONS_METRIC, TRANSITIONS_HELP, ["flow", "from", "to"], registry=self.registry)
        done_types = Counter(DONE_METRIC, DONE_HELP, ["type"], registry=self.registry)
        self._demand_failures = Counter(DEMAND_FAILURE_METRIC, DEMAND_FAILURE_HELP, registry=self.registry)
        lane_hist = Histogram(
            LANE_SECONDS_METRIC, LANE_SECONDS_HELP, ["lane"], buckets=LANE_BOUNDS_S, registry=self.registry
        )
        job_hist = Histogram(
            JOB_SECONDS_METRIC, JOB_SECONDS_HELP, ["flow"], buckets=JOB_BOUNDS_S, registry=self.registry
        )
        start_hist = Histogram(
            START_SECONDS_METRIC, START_SECONDS_HELP, ["waited"], buckets=START_BOUNDS_S, registry=self.registry
        )
        self._start_hist = {waited: start_hist.labels(name) for waited, name in ((True, "dependency"), (False, "none"))}
        #: A series per phase and task labels, those of `models` at 0, so an increase over one sees its first task.
        self._phase_hist = Histogram(
            PHASE_SECONDS_METRIC,
            PHASE_SECONDS_HELP,
            ["phase", *_PHASE_LABELS],
            buckets=PHASE_BOUNDS_S,
            registry=self.registry,
        )
        for seeded in product((*TIMED_PHASES, RED_CHECKS, CI_WAIT), map(str, get_args(Size)), _SEEDED_EFFORTS, models):
            self._phase_hist.labels(*seeded)
        self._split_hist = Histogram(
            PHASE_TIME_METRIC,
            PHASE_TIME_HELP,
            ["phase", "kind", "size", "effort", "model", "time"],
            buckets=PHASE_BOUNDS_S,
            registry=self.registry,
        )
        self._step_hist = Histogram(
            STEP_SECONDS_METRIC, STEP_SECONDS_HELP, ["phase", "step"], buckets=PHASE_BOUNDS_S, registry=self.registry
        )
        self._lens_hist = Histogram(
            LENS_SECONDS_METRIC, LENS_SECONDS_HELP, ["lens"], buckets=PHASE_BOUNDS_S, registry=self.registry
        )
        idle_hist = Histogram(IDLE_METRIC, IDLE_HELP, ["event"], buckets=IDLE_BOUNDS_S, registry=self.registry)
        self._stay_seconds = Counter(STAY_METRIC, STAY_HELP, registry=self.registry)
        self._finished, self._time_budget = finished, time_budget
        self._budgets = Counter(BUDGET_METRIC, BUDGET_HELP, ["kind", "size", "budget"], registry=self.registry)
        for kind in (*listed("kind"), _UNKNOWN):  # each series made at 0, so an increase over it sees the first task
            for size in _SIZES:
                for verdict in ("within", "over") if time_budget(kind, size) else ("none",):
                    self._budgets.labels(kind, size, verdict)
        #: The events of the gap machines the tables declare, and the claim: the `event` label's whole vocabulary.
        gap_events = {CLAIMED, *(e for name in GAP_MACHINES & self._tables.keys() for e in self._tables[name].moves)}
        self._idle_hist = {event: idle_hist.labels(event) for event in sorted(gap_events)}
        #: The declared moves, by `(machine, source, target)`, each series made at 0; a self loop is no move.
        declared = [(BOARD, t["source"], t["target"]) for t in board["transitions"] if t["source"] != t["target"]]
        for name in self._names:
            for event in sorted(self._tables[name].moves):
                for source, targets in self._tables[name].moves[event].items():
                    declared += [(name, source, target) for target in targets if source != target]
        self._moves, self._transitions = moves, {move: moves.labels(*move) for move in declared}
        self._attentions = Counter(ATTENTION_METRIC, ATTENTION_HELP, ["step"], registry=self.registry)
        self._reached = Counter(REACHED_METRIC, REACHED_HELP, ["flow", "state"], registry=self.registry)
        delivery = [(name, s["id"]) for name in DELIVERY_MACHINES if name in machines for s in machines[name]["states"]]
        for step in ("review", _NO_STEP, *(f"{name}:{state}" for name, state in delivery)):
            self._attentions.labels(step)  # each series made at 0, as the transitions are
        for state in delivery:
            self._reached.labels(*state)
        self._done_types = done_types
        for kind in (*sorted(listed("type")), "", OTHER_TYPE):
            done_types.labels(kind)
        self._lane_family = lane_hist
        self._lane_hist = {state["id"]: lane_hist.labels(state["id"]) for state in board["states"]}
        self._job_hist = {name: job_hist.labels(name) for name in self._names if self._tables[name].finals}
        self._lanes: dict[str, str] = {}
        self._lane_since: dict[str, float] = {}
        self._where: dict[tuple[str, str], frozenset[str]] = {}
        self._run_start: dict[tuple[str, str], float] = {}
        #: When each task in the working lane last moved or took a work event; its OTel records are read at the scrape.
        self._last: dict[str, float] = {}
        #: The open stay of each task in the working lane, dropped when it leaves for any lane.
        self._stays: dict[str, _Stay] = {}
        self._lock = threading.Lock()

    def swap(
        self,
        machines: Mapping[str, dict],
        *,
        working: str,
        done: str,
        review: str,
        attention: str,
        over: Collection[str],
        work: Collection[str],
    ) -> None:
        """Count by another version of the Board machine: its states, its moves and the lane it gives each role."""
        board = machines[BOARD]
        with self._lock:
            self._tables = tables({**self._sessions, **machines})
            self._working, self._done, self._review = working, done, review
            self._attention, self._over, self._work = attention, set(over), set(work)
            self._lane_hist |= {state["id"]: self._lane_family.labels(state["id"]) for state in board["states"]}
            moves = [(BOARD, t["source"], t["target"]) for t in board["transitions"] if t["source"] != t["target"]]
            self._transitions |= {move: self._moves.labels(*move) for move in moves}

    def handle_lane(self, entry: Entry) -> None:
        task, lane = entry.fields.get("task"), entry.fields.get("lane")
        if not task or not lane:
            return
        at = entry.fields.get("time", entry.at)  # the move's own time, as the History holds it
        # read before anything is counted, so a read that fails leaves the entry to be taken again
        timed = self._phase_time(task, at) if lane == self._done else None
        finished = self._finished(task, at) if lane in (self._review, self._done) else None
        started = self._started(task, at) if lane == self._working else None
        step, reached = self._progress(task, at) if lane in (self._attention, self._done) else (None, set())
        kinds = self._listed("kind") if finished else ()
        types = self._listed("type") if lane == self._done else ()
        demand_failure = lane == self._done and DEMAND_FAILURE_LABEL in self._task_labels(task)
        with self._lock:
            source, since = self._lanes.get(task), self._lane_since.get(task)
            if source is None:
                source, since = self._moved(task, at)
            self._lanes[task] = lane
            if source == lane:
                return
            self._last.pop(task, None)
            if (stay := self._stays.pop(task, None)) and lane == self._review:
                stay.note(entry.at, "")  # the tail to Review is a silence too
                self._stay_seconds.inc(entry.at - stay.began)
                for event, seconds in stay.gaps:
                    self._idle_hist[event].observe(seconds)
            if lane == self._working:
                self._last[task] = entry.at
                self._stays[task] = _Stay(entry.at, entry.at)
            self._lane_since[task] = at
            if source in self._lane_hist and since is not None:
                self._lane_hist[source].observe(max(0.0, at - since))
            if (BOARD, source, lane) in self._transitions:
                self._transitions[BOARD, source, lane].inc()
            if finished:
                self._count_budget(kinds, *finished)
            if started:
                waited, seconds = started
                self._start_hist[waited].observe(max(0.0, seconds))
            if lane == self._attention:
                left = "review" if source == self._review else step if source == self._working else None
                self._attentions.labels(left or _NO_STEP).inc()
            if lane == self._done:
                for state in reached:
                    self._reached.labels(*state).inc()
                kind = entry.fields.get("type") or ""
                self._done_types.labels(_valued(types, kind, OTHER_TYPE) if kind else "").inc()
                if demand_failure:
                    self._demand_failures.inc()
                labels, seconds, silent, stepped, lenses = timed or ({}, {}, None, {}, {})
                for phase, spent in seconds.items():
                    self._phase_hist.labels(phase, *(labels[name] for name in _PHASE_LABELS)).observe(spent)
                    if silent is not None:
                        for split, part in (("working", spent - silent[phase]), ("silent", silent[phase])):
                            self._split_hist.labels(phase=phase, time=split, **labels).observe(part)
                for (phase, step), spent in stepped.items():
                    self._step_hist.labels(phase, step).observe(spent)
                for lens, spent in lenses.items():
                    self._lens_hist.labels(lens).observe(spent)
            if lane in self._over:
                self._background.pop(task, None)

    def _count_budget(self, kinds: Sequence[str], kind: str | None, size: object, worked: float) -> None:
        kind = _valued(kinds, str(kind), _UNKNOWN) if kind else _UNKNOWN
        size = str(size) if str(size) in _SIZES else _UNKNOWN
        budget = self._time_budget(kind, size)
        verdict = "none" if budget is None else "within" if worked <= budget else "over"
        self._budgets.labels(kind, size, verdict).inc()

    def handle_event(self, entry: Entry) -> None:
        machine, event = entry.fields.get("machine"), entry.fields.get("event")
        key = entry.fields.get("task") or entry.fields.get("run")
        if not key or not event:
            return
        with self._lock:
            if machine == _HARNESS and event in _JOBS_OVER and entry.fields.get("task"):
                self._jobs(key, float(entry.fields.get("time") or entry.at), waiting(entry.fields.get("data")))
            if key in self._stays and machine in GAP_MACHINES and event in self._idle_hist:
                self._stays[key].note(entry.at, event)
            if key in self._last and machine in self._work:
                self._last[key] = max(self._last[key], entry.at)
            table = self._tables.get(machine) if isinstance(machine, str) else None
            if table is None:
                return
            before = self._where.get((machine, key), frozenset())
            after = table.place(before, event)
            if not after:
                return  # no state the key may be in declares the event: it stays where it was
            if machine in self._names:
                for source, target in table.steps(before, event):
                    if (machine, source, target) in self._transitions:
                        self._transitions[machine, source, target].inc()
            if after <= table.finals:
                self._where.pop((machine, key), None)
            else:
                self._where[machine, key] = after
            if entry.fields.get("task") or machine not in self._job_hist:
                return
            started = self._run_start.setdefault((machine, key), entry.at)
            if after <= table.finals:
                del self._run_start[machine, key]
                self._job_hist[machine].observe(max(0.0, entry.at - started))

    def _jobs(self, task: str, at: float, running: bool) -> None:
        """Open `task`'s job interval at `at` when a job is `running`, else close the open one."""
        held = self._background.get(task, [])
        if running == bool(held and held[-1][1] is None):
            return
        self._background[task] = [*held, [at, None]] if running else [*held[:-1], [held[-1][0], at]]

    def background(self) -> dict[str, list]:
        """Each open task's background job intervals."""
        with self._lock:
            return dict(self._background)

    def active(self) -> dict[str, float]:
        """The last activity of each working task whose harness reads active or whose holder a running shell keeps busy."""
        working = {task["id"] for task in self._open_tasks() if task["state"] == self._working}
        with self._lock:
            return {
                task: last
                for task, last in self._last.items()
                if task in working and (self._where.get((_HARNESS, task)) == {"active"} or self._running(task))
            }


def start(
    feed: Any,
    board: Any,
    log: EventLog,
    state: Bucket,
    stop: StopEvent,
    lane_path: Callable[[str], list[dict]],
    work: Callable[[], Collection[str]] = tuple,
    sessions: Mapping[str, dict] = {},
    phase_time: Callable[..., PhaseTime | None] | None = None,
    finish_time: Callable[..., tuple[str | None, object, float] | None] | None = None,
    delivery_progress: Callable[..., tuple[str | None, set[tuple[str, str]]]] | None = None,
    start_time: Callable[..., tuple[bool, float] | None] | None = None,
    task_labels: Callable[[str], Collection[str]] = lambda _task: (),
) -> FlowAggregates:
    """Follow the lane and machine streams until `stop`, each from where its consumer last acked, keeping the last
    activity and the background jobs in `state` after each batch that changed them, and once at start; the aggregates it
    counts in are returned.
    `lane_path` answers a task's recorded lane changes, `phase_time` (`HistoryStore.phase_time`) its time per phase and
    step, of which a board naming no phase machine observes none; with one, each recently used model's phase series
    are made at 0. `finish_time` (`HistoryStore.finish_time`) its
    time at the move that first finished it, `delivery_progress` (`HistoryStore.delivery_progress`) its delivery steps,
    `start_time` (`HistoryStore.start_time`) its time to start and `task_labels` (`HistoryStore.task_labels`) its labels."""

    def moved(task: str, at: float) -> tuple[str | None, float | None]:
        path = lane_path(task)
        for index, step in enumerate(path):
            # the store keeps a time to the microsecond, the lane entry's `at` as the clock read it
            if math.isclose(step["at"], at, rel_tol=0, abs_tol=1e-5):
                return step["from"], path[index - 1]["at"] if index else None
        return None, None

    def silences(task: str) -> list | None:
        quiet = session_activity.quiet(state, task)
        if quiet is not None:
            for start, end in aggregates.background().get(task, []):  # a job with no end still runs
                quiet = session_activity.without(quiet, start, math.inf if end is None else end)
        return quiet

    def timed(task: str, at: float) -> PhaseTime | None:
        if phase_time is None or not feed.phase_machine:
            return None
        working, done = feed.roles.meant(WORKING), feed.roles.resting_end
        return phase_time(task, at, feed.phase_machine, working, done, silences(task))

    def finished(task: str, at: float) -> tuple[str | None, object, float] | None:
        if finish_time is None:
            return None
        ends = (feed.roles.meant(REVIEW), feed.roles.resting_end)
        return finish_time(task, at, feed.roles.meant(WORKING), ends, silences(task))

    def begun(task: str, at: float) -> tuple[bool, float] | None:
        if start_time is None:
            return None
        return start_time(task, at, feed.roles.meant(WORKING), feed.roles.meant(WAITING))

    def progressed(task: str, at: float) -> tuple[str | None, set[tuple[str, str]]]:
        if delivery_progress is None:
            return None, set()
        roles = feed.roles
        return delivery_progress(
            task, at, DELIVERY_MACHINES, roles.meant(WORKING), roles.meant(REVIEW), roles.resting_end
        )

    def lanes() -> dict[str, str]:
        roles = feed.roles
        working, review, attention = roles.meant(WORKING), roles.meant(REVIEW), roles.meant(ATTENTION)
        return dict(working=working, done=roles.resting_end, review=review, attention=attention)

    jobs = kept.load_map(state, BACKGROUND)
    aggregates = FlowAggregates(
        feed.machines,
        **lanes(),
        work=work(),
        sessions=sessions,
        running=lambda task: "busy" in ((board.read(task) or {}).get("actorMemory") or {}),
        open_tasks=lambda: feed.open_tasks(()),
        moved=moved,
        phase_time=timed,
        final=feed.roles.final,
        background=jobs,
        finished=finished,
        time_budget=feed.time_budget,
        delivery_progress=progressed,
        models=session_tasks.models(log.engine, time.time() - _SEEDED_S) if feed.phase_machine else (),
        listed=TaskLists(log.engine).keys,
        started=begun,
        task_labels=task_labels,
    )
    written: dict[str, float] | None = None
    guard = threading.Lock()  # a thread reads each stream

    def keep() -> None:
        nonlocal written, jobs
        with guard:  # a failure reaches the reader, which tries again before it acks the batch
            if (running := aggregates.background()) != jobs:
                for task in jobs.keys() | running.keys():
                    if jobs.get(task) != running.get(task):
                        kept.keep_entry(state, BACKGROUND, task, running.get(task))
                jobs = running
            if (found := aggregates.active()) != written:
                kept.keep(state, ACTIVE, found)
                written = found

    keep()
    over = lambda: (feed.roles.resting_end, feed.roles.final)  # noqa: E731
    feed.on_swapped(lambda: aggregates.swap(feed.machines, over=over(), work=work(), **lanes()))
    for stream, handle in ((lane_events.STREAM, aggregates.handle_lane), (events.STREAM, aggregates.handle_event)):
        reader = log.read(readers.flow_aggregates(stream), [stream])
        threading.Thread(
            target=reader.run,
            args=(handle, stop),
            kwargs={"transient": (OperationalError, Unavailable), "after_batch": keep},
            name=f"flow-{stream}",
            daemon=True,
        ).start()
    return aggregates


def no_event_exposition(active: Mapping[str, float], now: float) -> str:
    """The no-event gauge at `now`: the longest silence of the tasks in `active`, no series when there is none."""
    quiet = f"{NO_EVENT_METRIC} {max(now - min(active.values()), 0.0)}\n" if active else ""
    return f"# HELP {NO_EVENT_METRIC} {NO_EVENT_HELP}\n# TYPE {NO_EVENT_METRIC} gauge\n{quiet}"


def metrics_of(state: Bucket, clock: Callable[[], float] = time.time) -> Callable[[], str]:
    """The no-event gauge counted at `clock` from the last activity `start` kept, each task's later OTel record read at the
    scrape; empty before it kept any."""

    def read() -> str:
        try:
            active = kept.load(state, ACTIVE)
            active = active and {
                task: max(last, session_activity.entry(state, task)["at"]) for task, last in active.items()
            }
        except Exception:  # the bucket is unreachable: the gauge has no series this scrape
            logger.warning("flow-aggregates: the last activity was not read", exc_info=True)
            return ""
        return "" if active is None else no_event_exposition(active, clock())

    return read
