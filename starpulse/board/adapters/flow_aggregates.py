"""The flow aggregates Grafana draws, counted as each entry is appended and carried on across a worker replacement.

`starpulse_tasks_done_total{type}` counts the lane entries into the done lane, `starpulse_machine_transitions_total`
the moves along each transition a machine declares (the board's lanes and every other machine's events), and
`starpulse_task_lane_duration_seconds` and `starpulse_job_run_duration_seconds` the seconds a task stayed in a lane and a
run took from its first event to its machine's final state. `starpulse_task_phase_seconds` is the In Progress seconds of
each task reaching done, per phase. `starpulse_harness_active_no_event_seconds` is the seconds
since the last lane move, work event or tool call of each working task whose harness reads `active` or whose holder a
running shell keeps busy; it ages with no entry, so the log keeps the last activity and `no_event_exposition` counts it
at scrape. The `contexts` worker runs `start`, keeps the text in the log, and the Page API relays it on `/metrics`. A
replacement adds its counts to the kept text and its durable readers take the entries appended while none ran.
"""

import threading
import time
from collections.abc import Callable, Collection, Iterable, Mapping
from typing import Any

from sqlalchemy.exc import OperationalError

from starpulse.board.adapters.alert_owner_metrics import escape_label
from starpulse.event_log import events, lane_events, readers
from starpulse.event_log.event_log import Entry, EventLog
from starpulse.event_log.kept_text import carrying, kept_state, kept_text
from starpulse.event_log.wake import StopEvent
from starpulse.machine_engine.model.transitions import Table, tables

BOARD = "board"
TEXT = "flows.aggregates"
ACTIVE = "flows.active"
DONE_METRIC = "starpulse_tasks_done_total"
DONE_HELP = "Lane entries into the done lane, per task type; a type the board does not declare counts as other."
TRANSITIONS_METRIC = "starpulse_machine_transitions_total"
TRANSITIONS_HELP = "Moves along a transition a machine declares, per machine, source state and target state."
LANE_SECONDS_METRIC = "starpulse_task_lane_duration_seconds"
LANE_SECONDS_HELP = "Seconds a task stayed in a lane, observed when it left, per lane."
JOB_SECONDS_METRIC = "starpulse_job_run_duration_seconds"
JOB_SECONDS_HELP = (
    "Seconds from a job's first event to its machine's final state, per machine; a job is an instance keyed by a run."
)
PHASE_SECONDS_METRIC = "starpulse_task_phase_seconds"
PHASE_SECONDS_HELP = (
    "In Progress seconds of a task per phase, observed when it reaches done, by kind, size, effort and model."
)
NO_EVENT_METRIC = "starpulse_harness_active_no_event_seconds"
NO_EVENT_HELP = (
    "Seconds since the last lane move, work event or tool call of a working task, per task, whose harness reads active "
    "or whose settled holder a running shell keeps busy; no series when none."
)
#: Upper bounds, in seconds, of a lane stay (a minute to a week), of a job run (a second to four hours) and of a task's
#: time in one phase (a minute to four hours).
LANE_BOUNDS_S = (60.0, 300.0, 900.0, 3600.0, 14400.0, 43200.0, 86400.0, 259200.0, 604800.0)
JOB_BOUNDS_S = (1.0, 5.0, 15.0, 60.0, 300.0, 900.0, 3600.0, 14400.0)
PHASE_BOUNDS_S = (60, 120, 180, 300, 450, 600, 900, 1200, 1800, 2700, 3600, 5400, 7200, 10800, 14400)
#: The `type` label of a done task whose type the board does not declare.
OTHER_TYPE = "other"
_HARNESS, _COMMAND = "harness", "TOOL_USED"


class _Histogram:
    def __init__(self, bounds: tuple[float, ...]) -> None:
        self.bounds = bounds
        self.counts = [0] * len(bounds)
        self.total = 0
        self.seconds = 0.0

    def observe(self, seconds: float) -> None:
        self.counts = [count + (seconds <= bound) for count, bound in zip(self.counts, self.bounds, strict=True)]
        self.total += 1
        self.seconds += seconds

    def lines(self, metric: str, *labels: tuple[str, str]) -> str:
        series = ",".join(f'{label}="{escape_label(value)}"' for label, value in labels)
        buckets = "".join(
            f'{metric}_bucket{{{series},le="{bound:g}"}} {count}\n'
            for bound, count in zip(self.bounds, self.counts, strict=True)
        )
        return (
            f'{buckets}{metric}_bucket{{{series},le="+Inf"}} {self.total}\n'
            f"{metric}_sum{{{series}}} {self.seconds}\n{metric}_count{{{series}}} {self.total}\n"
        )


class FlowAggregates:
    """Counts the lane and machine entries it is handed; `machines` are the ones that give counters, `sessions` the
    harness machines whose states only the no-event gauge reads. `moved` answers, for a task first seen, the lane it left
    for the move recorded at a time and when it had entered that lane, both None for its creation. `phase_time` answers,
    for a task that reached done at a time, its labels and its seconds per phase, or None."""

    def __init__(
        self,
        machines: Mapping[str, dict],
        working: str,
        done: str,
        work: Collection[str] = (),
        sessions: Mapping[str, dict] = {},
        types: Collection[str] = (),
        running: Callable[[str], bool] = lambda _task: False,
        open_tasks: Callable[[], Iterable[Mapping[str, Any]]] = lambda: (),
        moved: Callable[[str, float], tuple[str | None, float | None]] = lambda _task, _at: (None, None),
        phase_time: Callable[[str, float], tuple[Mapping[str, str], Mapping[str, float]] | None] = lambda _task, _at: (
            None
        ),
    ) -> None:
        self._working, self._done, self._types, self._work = working, done, set(types), set(work)
        self._running, self._open_tasks, self._moved = running, open_tasks, moved
        self._phase_time = phase_time
        #: One histogram per phase and task labels, each made by its first observation.
        self._phase_hist: dict[tuple[tuple[str, str], ...], _Histogram] = {}
        self._tables: dict[str, Table] = tables({**sessions, **machines})
        self._names = [name for name in machines if name in self._tables]
        board = machines.get(BOARD, {"states": (), "transitions": ()})
        #: The declared moves, by `(machine, source, target)`; a self loop is no move.
        self._transitions: dict[tuple[str, str, str], int] = {
            (BOARD, t["source"], t["target"]): 0 for t in board["transitions"] if t["source"] != t["target"]
        }
        for name in self._names:
            for event in sorted(self._tables[name].moves):
                for source, targets in self._tables[name].moves[event].items():
                    self._transitions.update({(name, source, target): 0 for target in targets if source != target})
        self._done_types = dict.fromkeys((*sorted(self._types), "", OTHER_TYPE), 0)
        self._lane_hist = {state["id"]: _Histogram(LANE_BOUNDS_S) for state in board["states"]}
        self._job_hist = {name: _Histogram(JOB_BOUNDS_S) for name in self._names if self._tables[name].finals}
        self._lanes: dict[str, str] = {}
        self._lane_since: dict[str, float] = {}
        self._where: dict[tuple[str, str], frozenset[str]] = {}
        self._run_start: dict[tuple[str, str], float] = {}
        #: When each task in the working lane last moved or took a work event or tool call.
        self._last: dict[str, float] = {}
        self._lock = threading.Lock()

    def handle_lane(self, entry: Entry) -> None:
        task, lane = entry.fields.get("task"), entry.fields.get("lane")
        if not task or not lane:
            return
        at = entry.fields.get("time", entry.at)  # the move's own time, as the History holds it
        # read before anything is counted, so a read that fails leaves the entry to be taken again
        timed = self._phase_time(task, at) if lane == self._done else None
        with self._lock:
            source, since = self._lanes.get(task), self._lane_since.get(task)
            if source is None:
                source, since = self._moved(task, at)
            self._lanes[task] = lane
            if source == lane:
                return
            self._last.pop(task, None)
            if lane == self._working:
                self._last[task] = entry.at
            self._lane_since[task] = at
            if source in self._lane_hist and since is not None:
                self._lane_hist[source].observe(max(0.0, at - since))
            if (BOARD, source, lane) in self._transitions:
                self._transitions[BOARD, source, lane] += 1
            if lane == self._done:
                kind = entry.fields.get("type") or ""
                self._done_types["" if not kind else kind if kind in self._types else OTHER_TYPE] += 1
                labels, seconds = timed or ({}, {})
                for phase, spent in seconds.items():
                    key = (("phase", phase), *labels.items())
                    self._phase_hist.setdefault(key, _Histogram(PHASE_BOUNDS_S)).observe(spent)

    def handle_event(self, entry: Entry) -> None:
        machine, event = entry.fields.get("machine"), entry.fields.get("event")
        key = entry.fields.get("task") or entry.fields.get("run")
        if not key or not event:
            return
        with self._lock:
            if key in self._last and (machine in self._work or (machine == _HARNESS and event == _COMMAND)):
                self._last[key] = max(self._last[key], entry.at)
            table = self._tables.get(machine) if isinstance(machine, str) else None
            if table is None:
                return
            before = self._where.get((machine, key), frozenset())
            after = table.place(before, event, lenient=False)
            if not after:
                return  # no state the key may be in declares the event: it stays where it was
            if machine in self._names:
                for source, target in table.steps(before, event):
                    if (machine, source, target) in self._transitions:
                        self._transitions[machine, source, target] += 1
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

    def exposition(self) -> str:
        """Prometheus text of the counters and histograms, every declared series from the first scrape at 0."""
        with self._lock:
            moves = "".join(
                f'{TRANSITIONS_METRIC}{{flow="{escape_label(flow)}",from="{escape_label(source)}",to="{escape_label(target)}"}} {count}\n'
                for (flow, source, target), count in self._transitions.items()
            )
            text = (
                f"# HELP {TRANSITIONS_METRIC} {TRANSITIONS_HELP}\n# TYPE {TRANSITIONS_METRIC} counter\n{moves}"
                if moves
                else ""
            )
            done = "".join(
                f'{DONE_METRIC}{{type="{escape_label(kind)}"}} {count}\n' for kind, count in self._done_types.items()
            )
            text += f"# HELP {DONE_METRIC} {DONE_HELP}\n# TYPE {DONE_METRIC} counter\n{done}"
            for metric, help_, label, hists in (
                (LANE_SECONDS_METRIC, LANE_SECONDS_HELP, "lane", self._lane_hist),
                (JOB_SECONDS_METRIC, JOB_SECONDS_HELP, "flow", self._job_hist),
            ):
                if hists:
                    text += f"# HELP {metric} {help_}\n# TYPE {metric} histogram\n"
                    text += "".join(hist.lines(metric, (label, value)) for value, hist in hists.items())
            if self._phase_hist:
                text += f"# HELP {PHASE_SECONDS_METRIC} {PHASE_SECONDS_HELP}\n# TYPE {PHASE_SECONDS_METRIC} histogram\n"
                text += "".join(hist.lines(PHASE_SECONDS_METRIC, *key) for key, hist in self._phase_hist.items())
            return text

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
    stop: StopEvent,
    lane_path: Callable[[str], list[dict]],
    work: Collection[str] = (),
    sessions: Mapping[str, dict] = {},
    types: Collection[str] = (),
    phase_time: Callable[[str, float, str, str, str], tuple[dict[str, str], dict[str, float]] | None] | None = None,
) -> None:
    """Follow the lane and machine streams until `stop`, each from where its consumer last acked, and keep the text in
    `log` after each batch that changed it, and once at start. `lane_path` answers a task's recorded lane changes, and
    `phase_time` (`HistoryStore.phase_time`) its time per phase; a board naming no phase machine observes none."""

    def moved(task: str, at: float) -> tuple[str | None, float | None]:
        path = lane_path(task)
        for index, step in enumerate(path):
            if step["at"] == at:
                return step["from"], path[index - 1]["at"] if index else None
        return None, None

    def timed(task: str, at: float) -> tuple[dict[str, str], dict[str, float]] | None:
        if phase_time is None or not feed.phase_machine:
            return None
        return phase_time(task, at, feed.phase_machine, feed.roles.working, feed.roles.done)

    carry = carrying(str(log.state(TEXT)[1] or ""))
    aggregates = FlowAggregates(
        feed.machines,
        feed.roles.working,
        feed.roles.done,
        work=work,
        sessions=sessions,
        types=types,
        running=lambda task: "busy" in ((board.read(task) or {}).get("actorMemory") or {}),
        open_tasks=lambda: feed.open_tasks(()),
        moved=moved,
        phase_time=timed,
    )
    written: tuple[str, dict[str, float]] | None = None
    guard = threading.Lock()  # a thread reads each stream

    def keep() -> None:
        nonlocal written
        with guard:  # a failure reaches the reader, which tries again before it acks the batch
            found = (aggregates.exposition(), aggregates.active())
            if found != written:
                log.put_state(TEXT, carry(found[0]))
                log.put_state(ACTIVE, found[1])
                written = found

    keep()
    for stream, handle in ((lane_events.STREAM, aggregates.handle_lane), (events.STREAM, aggregates.handle_event)):
        reader = log.read(readers.flow_aggregates(stream), [stream])
        threading.Thread(
            target=reader.run,
            args=(handle, stop),
            kwargs={"transient": (OperationalError,), "after_batch": keep},
            name=f"flow-{stream}",
            daemon=True,
        ).start()


def no_event_exposition(active: Mapping[str, float], now: float) -> str:
    """The no-event gauge at `now`: a series per task in `active`, none when there is none."""
    quiet = "".join(
        f'{NO_EVENT_METRIC}{{task="{escape_label(task)}"}} {max(now - last, 0.0)}\n' for task, last in active.items()
    )
    return f"# HELP {NO_EVENT_METRIC} {NO_EVENT_HELP}\n# TYPE {NO_EVENT_METRIC} gauge\n{quiet}"


def metrics_of(log: EventLog, clock: Callable[[], float] = time.time) -> Callable[[], str]:
    """The text `start` last kept, with the no-event gauge counted at `clock`; empty before any was kept."""
    text, active = kept_text(log, TEXT), kept_state(log, ACTIVE)

    def read() -> str:
        kept = text()
        return kept + no_event_exposition(active(), clock()) if kept else ""

    return read
