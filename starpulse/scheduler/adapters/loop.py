"""The scheduler loop: admits Ready tasks into sessions as capacity allows, and records each run.

It wakes on events, never on a dispatch timer: a task entering the eligible lane (or becoming workable there), a
session stopping, the toggle turning on, a capacity dimension crossing its limit (`wake`) and the feed's `scheduler`
status of a sample that leaves room for a task admission turned away. Each wake is one `tick`:

1. a run whose task left the eligible lane and In Progress is finished and observed on `/metrics` (its outcome is the
   lane it went to, its duration and its resource peak); a session that stops while the task is still in those lanes is
   finished as `session-ended` and held out of admission until the task leaves them;
2. while the switch is on and the clock is outside the quiet hours, `decide` ranks the Ready tasks and the loop starts the first admitted, then decides again over
   readings that carry that run's demand, until none is admitted.

A pick whose start still waits keeps its run, listed nowhere and holding no capacity of its own, until it is sent or
withdrawn.

A run holds its capacity from its start until its task leaves In Progress, or, once the task was claimed, until it returns to a lane the loop admits from. While the harness has not yet seen its session
active the loop adds its demand to the sampler's readings itself; once it is active the sampler counts it. The one wake
a timer makes (`period`) only finishes runs.

The runs in flight, each task's last start time and the last capacity sample live in the history store, so a restart
restores them. A start still inside `START_COOLDOWN` is not admitted again when that restore misses the run; its time is
kept before the start is sent, so a restart while the session still launches finds the task cooling.
"""

import logging
import queue
import threading
import time
from collections import Counter
from collections.abc import Callable, Container, Generator, Hashable, Mapping
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, replace
from typing import Any

from starpulse.board.model.board_feed import BoardFeed
from starpulse.contracts.events.adapter_records import StartFailedError
from starpulse.contracts.values.state_values import Role
from starpulse.contracts.values.store_values import BlockName, Dimension, Verdict
from starpulse.event_log.asks import start_requests
from starpulse.event_log.log.event_log import EventLog
from starpulse.event_log.sessions import activity as session_activity
from starpulse.event_log.sessions import tasks as session_tasks
from starpulse.event_log.state.bucket import Bucket
from starpulse.event_log.state.kept import keep, load
from starpulse.event_log.store.machine_registry import TASK_MACHINE
from starpulse.event_log.wakes.wake import StopEvent
from starpulse.harness.model.harness import HARNESS
from starpulse.machine_engine.model.phase import phase_machine, waits
from starpulse.scheduler.adapters.run_metrics import RunMetrics
from starpulse.scheduler.model.admission import (
    Decision,
    decide,
    demand,
    gate_verdicts,
    needs_operator,
    tier_of,
)
from starpulse.scheduler.model.changes import record
from starpulse.scheduler.model.config import Scheduler
from starpulse.scheduler.model.harness_setting import DEFAULT as DEFAULT_HARNESS
from starpulse.scheduler.model.harness_setting import HarnessSetting
from starpulse.scheduler.model.inputs import STALE_S, points
from starpulse.scheduler.model.quiet_hours import QuietHours
from starpulse.scheduler.model.sampler import Reading, Sampler
from starpulse.scheduler.model.start_failure import permanent, session_counts, sessions_full
from starpulse.scheduler.model.state import (
    HARNESS_HOLDS_KEY,
    START_COOLDOWN,
    USAGE_LIMIT,
    SchedulerState,
    holds_of,
)
from starpulse.scheduler.model.toggle import Toggle
from starpulse.scheduler.model.usage_limit import until as usage_until

logger = logging.getLogger(__name__)

SESSION_ENDED = "session-ended"
SESSION_GONE = "session-gone"
HELD_KEY = "scheduler.held"
START_BACKOFF = 30.0
#: Seconds the loop waits for an event when it cannot read its deadlines, before it ticks and reads them again.
DEADLINE_RETRY = 30.0
BACKOFF_EXPONENT_MAX = 30  # START_BACKOFF * 2**30 is past the cap; a larger exponent overflows a float at 1024
#: Seconds a full session-start limit holds the whole queue back: it refuses every task alike, so no task is skipped alone.
#: The first refusal waits `START_BACKOFF`; each further one doubles it, up to this cap, and a start that lands resets it.
SESSIONS_FULL_BACKOFF_MAX = 5 * 60.0
#: Seconds admission for a harness halts after a start failure no retry can cure, before one start tries again.
START_HALT = 60 * 60.0
#: Admission verdicts counted so far, `{"admitted": n, "refused": n}`, kept in the `state` bucket for `/metrics`.
TALLY_KEY = "scheduler.decisions"
#: The per-gate tally behind `starpulse_autopilot_gate_decisions_total`, keyed `<gate>/<verdict>`.
GATE_TALLY_KEY = "scheduler.gate_decisions"
#: The short ring of gate readings and block reasons kept in the `state` bucket, newest last.
GATE_HISTORY_KEY = "scheduler.gate_history"
GATE_HISTORY_MAX = 100
#: How many of the newest rows the `scheduler` query serves.
GATE_HISTORY_SERVED = 20
#: Seconds an unchanged block reason waits before the history keeps another row of readings.
GATE_HISTORY_EVERY = 300.0
#: The gate the starter's full live-session limit shows as, beside the capacity dimensions.
START_LIMIT = BlockName.START_LIMIT
#: What `outlook`'s next pick says of a merged Ready task no session will start.
DELIVERED = "delivered, awaiting criteria"
#: The dimensions a host reading measures, so a run's peak is how far they rose while it ran.
_HOST = (Dimension.CPU, Dimension.MEMORY)
_SETTLED = "SESSION_SETTLED"


def _overlaid(seen: Mapping[str, Any] | None, at: float, now: float) -> Mapping[str, Any] | None:
    """`seen`, a session's harness row, read with the time of its last OTel record: a record newer than the row's last event
    and inside `STALE_S` of `now` shows the session at work, whatever a mid-turn reply set it to, and moves its time up. A
    settled turn is not at work: its last records are older than its settle."""
    if seen is None or at <= seen["active"] or now - at > STALE_S:
        return seen
    last = seen["trail"][-1]["event"] if seen["trail"] else ""
    if seen["state"] == "active" or (seen["state"] == "stopped" and last != _SETTLED):
        return {**seen, "state": "active", "active": at}
    return seen


def _run_from(fields: Mapping[str, Any]) -> _Run | None:
    """One saved run, or None when the row cannot be a `_Run`."""
    try:
        return _Run(
            str(fields["session"]),
            str(fields["tier"]),
            int(fields["points"]),
            float(fields["started_at"]),
            dict(fields["demand"]),
            dict(fields["baseline"]),
            dict(fields.get("peak") or {}),
            str(fields.get("harness") or DEFAULT_HARNESS),
            bool(fields.get("claimed", False)),
            bool(fields.get("handed", False)),
        )
    except KeyError, TypeError, ValueError:
        return None


@dataclass
class _Run:
    """One started session: its address, what it was admitted at, the host's load when it began and the most it has drawn."""

    session: str
    tier: str
    points: int
    started_at: float
    demand: Mapping[str, float]
    baseline: Mapping[str, float]
    peak: dict[str, float] = field(default_factory=dict)
    harness: str = DEFAULT_HARNESS
    claimed: bool = False  # the task was seen In Progress: a return to Ready means its session let go
    handed: bool = False  # the start went to the task actor, which answered no session: none exists until it moves


class Loop:
    """Picks admitted tasks and hands each to `start`, which the task actor answers by starting its session.

    `start` takes a task id and answers the session's address when it knows it (the handoff to the task actor answers
    none), raising `StartFailedError` when it cannot; `lane` is the
    eligible lane, `merged` says whether a task's own pull
    request has merged, which leaves the task unstarted whatever its lane, `clock` is the loop's notion of now,
    `quiet_hours` answers the window in which it admits nothing, read on every pass so Admin's change holds, `log` is the
    history store a restart restores in-flight runs and start times from, and `transcript` answers when a session's
    transcript was last written, which lists a session the harness machine does not key to its task, and `end` ends a
    task's idle sessions, which a run gone without ever claiming its task needs because no lane entry ends it.
    """

    def __init__(
        self,
        *,
        feed: BoardFeed,
        policy: Scheduler,
        toggle: Toggle,
        sampler: Sampler,
        runs: RunMetrics,
        log: EventLog,
        state: Bucket,
        start: Callable[..., str],
        lane: str,
        merged: Callable[[Mapping[str, Any]], bool] = lambda agent: False,
        clock: Callable[[], float] = time.time,
        quiet_hours: Callable[[], QuietHours | None] = lambda: None,
        room: Callable[[], bool] = lambda: True,
        harness: HarnessSetting | None = None,
        opens: Callable[[], str] = lambda: DEFAULT_HARNESS,
        transcript: Callable[[str], float | None] = lambda session: None,
        end: Callable[[str], None] = lambda task: None,
    ) -> None:
        self._feed = feed
        self._policy = policy
        self._toggle = toggle
        self._sampler = sampler
        self._runs = runs
        self._start = start
        self._lane = lane
        self._merged = merged
        self._clock = clock
        self._quiet_hours = quiet_hours
        self._room = room
        self._harness = harness
        self._opens = opens
        self._transcript = transcript
        self._end = end
        self._log = log
        self._bucket = state
        self._state = SchedulerState(state)
        self._running: dict[str, _Run] = {}
        self._queued: dict[str, _Run] = {}  # the picks whose start still waits: no session, so nothing counts them
        self._starts: dict[str, float] = {}
        self._kept: dict[str, Any] = {}
        self._parked: dict[str, _Run] = {}
        self._held: set[str] = self._load_held()
        self._paused: dict[str, dict[str, Any]] = self._load_pauses()
        self._skip_logged: str | None = None  # the last reason a tick logged for skipping admission
        self._full: tuple[int, float] = (0, 0.0)  # refusals while the session limit is full, and when to try again
        self._full_counts: tuple[int, int] = (0, 0)  # the live count and limit the last refusal named
        self._noted: dict[str, str] = {}  # the failed starts `note_failed` has kept, by reason
        #: The reason and named harness of each failed start the next tick learns.
        self._unlearned: queue.SimpleQueue[tuple[str, str]] = queue.SimpleQueue()
        self._slots_logged = False  # this run of ticks already logged skipping admission for a full session limit
        self._events: queue.Queue | None = None
        self.first_pass = threading.Event()  # set once `run_forever` has ticked once
        self._refusals_logged: dict[
            str, str | None
        ] = {}  # the Ready tasks whose refusal is already logged, with its cause
        self._pass = threading.local()  # `reads`: what this thread's pass already asked for (`reads_held`)
        self._blocked = False  # the last pass was refused for capacity: only a capacity event retries it
        self._sampled_at: float | None = None  # the sample of the last `scheduler` status the loop was offered
        self._restore()

    @property
    def _working(self) -> str | None:
        return self._feed.roles.working

    def admit_from(self, lane: str) -> None:
        """Admit from `lane` from here on, as another version of the Board machine names it."""
        self._lane = lane
        self.wake()

    def selected_harness(self) -> str:
        """The harness this loop starts on: the setting when one is wired, else Claude."""
        return self._harness.get() if self._harness is not None else DEFAULT_HARNESS

    def _opening_harness(self) -> str:
        """The harness a pick opens on: the selected one, unless `opens` says another takes new work for now."""
        return self._once("opens", self._opens)

    def sessions_by_harness(self) -> dict[str, dict[str, float]]:
        """Each harness's in-flight count against its session cap, for the capacity strip's hint."""
        use = self._sessions_used()
        names = set(use) | {self.selected_harness()}
        return {name: {"use": use.get(name, 0.0), "limit": self._policy.session_limit(name)} for name in sorted(names)}

    def _sessions_used(self) -> dict[str, float]:
        """Sessions per harness: the loop's runs that are at work, and each task held In Progress outside them, counted on
        the harness of its live session, else of its run, else on the default harness."""
        # A task awaiting its own PR's CI checks still holds its slot: see the ADR
        # "A Task Holds Its Session Slot Until Its Pull Request CI Finishes".
        use: dict[str, float] = {}
        now = self._clock()
        agents = self._open_agents()
        waiting = self._waiting()
        live = self._session_harnesses()
        for task, run in list(self._running.items()):
            if self._at_work(task, run, agents, now, waiting):
                harness = live.get(task, run.harness)
                use[harness] = use.get(harness, 0.0) + 1
        for task in self._held_outside(waiting):
            parked = self._parked.get(task)
            harness = live.get(task) or (parked.harness if parked else DEFAULT_HARNESS)
            use[harness] = use.get(harness, 0.0) + 1
        return use

    def _at_work(
        self, task: str, run: _Run, agents: Mapping[str, Mapping[str, Any]], now: float, waiting: Container[str]
    ) -> bool:
        """Whether a run's session holds a slot: its task is held In Progress, or still in the eligible lane with its start
        or last harness event or OTel record inside `STALE_S`. A task in any other lane holds none: its session is reaped or about to be.
        A run whose task was claimed then returned to the eligible lane holds none either: its session let the task go.
        A session at a prompt that never claimed its task is a resident process doing no work."""
        state = agents[task]["state"] if task in agents else None
        if task in waiting:
            return False  # its start waits for room: no session yet, so no slot, and it did not claim the task
        if state == self._working:
            run.claimed = True
            return True
        if state != self._lane or run.claimed:
            return False
        seen = self._session(task)
        if run.handed and not (seen and seen["active"] > run.started_at):
            return False  # its pick left the waiting starts and no session moved: the pick was withdrawn, not sent
        return now - max(run.started_at, self._heard(task, seen)) <= STALE_S

    def _session(self, task: str) -> Mapping[str, Any] | None:
        """The harness row of `task`'s session, read with its last OTel record (`_overlaid`)."""
        return _overlaid(self._feed.machine_task(HARNESS.name, task), self._heard_at(task), self._clock())

    def _heard(self, task: str, seen: Mapping[str, Any] | None) -> float:
        """When `task`'s session last moved the harness machine (`seen` is its row) or sent an OTel record."""
        return max(seen["active"] if seen else 0.0, self._heard_at(task))

    def _gone(
        self, task: str, run: _Run, agents: Mapping[str, Mapping[str, Any]], now: float, waiting: Container[str]
    ) -> bool:
        """Whether a run's task sits in a lane the loop admits from and its session has made no move inside `STALE_S`: the
        session ended without a Stop, so the run is no longer in flight and the task is Ready work again."""
        agent = agents.get(task)
        return agent is not None and agent["state"] == self._lane and not self._at_work(task, run, agents, now, waiting)

    def _still_queued(self, task: str, run: _Run, row: Mapping[str, Any] | None, waiting: Container[str]) -> bool:
        """Whether a run is a pick whose start still waits, its task's `row` still in the eligible lane."""
        in_lane = row is not None and row["state"] == self._lane
        return in_lane and run.handed and not run.claimed and task in waiting

    def _held_outside(self, waiting: Container[str]) -> set[str]:
        """The In Progress tasks `_running` does not hold that a session holds, idle on a wake or mid-turn: an idle session
        is still a resident process, so a stalled downstream fills the sessions cap instead of piling up In Progress. A
        task with no live session that waits for its start is not a held one."""
        live = self._live()
        ended = self._once("ended", lambda: self._feed.ended_in(HARNESS.name, self._working))
        return {
            agent["id"]
            for agent in self._feed.scheduled_tasks()
            if agent["state"] == self._working
            and agent["id"] not in ended
            and agent["id"] not in self._running
            and (agent["id"] in live or agent["id"] not in waiting)
        }

    def _waiting(self) -> dict[str, dict[str, Any]]:
        """The starts Sessions keeps waiting for room, by task; the task actor sends each."""
        return self._once("waiting", lambda: start_requests.waiting(self._bucket))

    def _spoken_for(self, harness: str) -> int:
        """The slots of `harness` no new pick may take, beside the sessions at work: one for each start on it waiting for a
        slot, which goes first, and one for each of its live sessions on an eligible-lane task that no run holds, as a
        park wake leaves. A start or session that names no harness is counted on `harness`."""
        waiting = self._waiting()
        live = self._session_harnesses()
        starting = self._resident() - waiting.keys() - set(self._running)
        return self._waiting_on(harness) + sum(live.get(task, harness) == harness for task in starting)

    def _waiting_on(self, harness: str) -> int:
        """The starts waiting for a slot on `harness`; one that names no harness is counted on it."""
        return sum(row["slot"] for row in self._waiting().values() if row.get("harness", harness) == harness)

    def _session_harnesses(self) -> dict[str, str]:
        """The harness of each task's session that has not ended."""

        def read() -> dict[str, str]:
            return {task: row.harness for task, row in session_tasks.unended(self._log.engine).items()}

        return self._once("session-harnesses", read)

    def _outside(self, states: tuple[str, ...] = ("active", "stopped")) -> dict[str, dict[str, Any]]:
        """The In Progress tasks a live session holds that `_running` does not: one a board start or the operator opened.

        A session is live when its harness machine is in `states` with an event inside `STALE_S`. `stopped` is
        live too: every mid-turn reply sets it until the next tool result, so a session running a tool or waiting on the
        model is `stopped` most of the time.
        """
        now = self._clock()
        recent = {seen["id"]: seen for seen in self._feed.machine_tasks(HARNESS.name, since=now - STALE_S)}
        found = {}
        for agent in self._feed.scheduled_tasks():
            task = agent["id"]
            if agent["state"] != self._working or task in self._running:
                continue
            at = self._heard_at(task)
            seen = recent.get(task) or (
                self._feed.machine_task(HARNESS.name, task) if at and now - at <= STALE_S else None
            )
            seen = _overlaid(seen, at, now)
            if seen is not None and seen["state"] in states and now - seen["active"] <= STALE_S:
                found[task] = {"agent": agent, "seen": seen}
        return found

    def _transcribed(self, seen: Mapping[str, Any]) -> dict[str, tuple[dict[str, Any], float]]:
        """The In Progress tasks neither `_running` nor `seen` holds whose assignee session wrote its transcript inside
        `STALE_S`: a session the harness machine keys to the branch it opened on, not the task it claimed since."""
        now = self._clock()
        found = {}
        for agent in self._feed.scheduled_tasks():
            task = agent["id"]
            if agent["state"] != self._working or task in self._running or task in seen:
                continue
            written = self._transcript(agent.get("assignee") or "")
            if written is not None and now - written <= STALE_S:
                found[task] = (agent, written)
        return found

    def wants(self, kind: str, data: Mapping[str, Any]) -> bool:
        """Whether a feed event (or a `wake`) can free or fill capacity: a task entering the eligible lane, a running task's
        own change, any task finishing, a harness session stopping, or the `scheduler` status of a new sample whose next
        pick would start. Every tool use is a harness move too, so only a stop counts. A tick publishes its status too,
        over the sample it ticked on, so a status wakes the loop once per sample: a start that keeps failing waits for
        the next sample."""
        if kind == "wake":
            return self._capacity_event()
        if kind == "scheduler":
            fresh = data["sampledAt"] != self._sampled_at
            self._sampled_at = data["sampledAt"]
            return fresh and data["enabled"] and (data.get("next") or {}).get("verdict") == Verdict.STARTING
        if kind == "task":
            if data["id"] in self._running or (self._blocked and data["id"] in self._parked):
                return not self._blocked or self._leaves(data["agent"]) and self._capacity_event()
            agent = data["agent"]
            if agent is None or agent["state"] == self._feed.roles.resting_end:
                return self._capacity_event()  # a finished task reorders the queue and may free what waited on it
            return not self._blocked and agent["state"] == self._lane
        if kind == "move":
            if data["machine"] != HARNESS.name:
                return False
            if data["agent"]["state"] == "stopped" or data["id"] in self._held:
                return self._capacity_event()
        return False

    def _leaves(self, agent: Mapping[str, Any] | None) -> bool:
        """Whether a running task's change takes it out of the eligible lanes and In Progress, which frees its slot."""
        return agent is None or agent["state"] not in (self._lane, self._working)

    def _capacity_event(self) -> bool:
        """A pressure crossing, a session ending, a run's own change or a task finishing: what retries a capacity refusal."""
        self._blocked = False
        return True

    def wake(self) -> None:
        """Run a tick on the loop's thread: the toggle turned on, or a capacity dimension crossed its limit."""
        if self._events is not None:
            self._events.put(("wake", {}))

    @contextmanager
    def reads_held(self) -> Generator[None]:
        """Within the block each setting the loop reads comes from one read of them all, and each waiting start, session
        record and ended session is asked for once: each is a server round trip that one pass wants many times over. A
        block inside another shares its reads."""
        held = getattr(self._pass, "reads", None)
        self._pass.reads = {} if held is None else held
        try:
            with self._log.holding():
                yield
        finally:
            self._pass.reads = held

    def _once[T](self, key: Hashable, read: Callable[[], T]) -> T:
        reads = getattr(self._pass, "reads", None)
        if reads is None:
            return read()
        if key not in reads:
            reads[key] = read()
        return reads[key]

    def _heard_at(self, task: str) -> float:
        return self._once(("heard", task), lambda: session_activity.entry(self._bucket, task)["at"])

    def tick(self, admit: bool = True) -> list[str]:
        """Finish and settle runs, then (with `admit` and the switch on) start every task capacity allows; the ids started.
        The tick reads the open tasks once, as the feed's index stood when it began."""
        with self._feed.one_read(), self.reads_held():
            return self._tick(admit)

    def _tick(self, admit: bool) -> list[str]:
        now = self._clock()
        agents = self._open_agents()
        self._observe()
        self._finish(now, agents)
        self._revive(now, agents)
        self._release(now, agents)
        self._learn_failed(now)
        if not admit:
            return []
        if (why := self._admission_off(now)) is not None:
            if why != self._skip_logged:
                logger.info("StarPulse scheduler: admission skipped: %s", why)
            self._skip_logged = why
            return []
        self._skip_logged = None
        return self._admit(now)

    def note_failed(self) -> None:
        """Keep each start the task actor newly failed for the next tick, from the thread that follows the failures: the
        actor forgives a failure once it parked the task, so a tick that read them later could miss one."""
        failed = start_requests.failed(self._bucket)
        named = start_requests.failed_harnesses(self._bucket)
        for task, reason in failed.items():
            if self._noted.get(task) != reason:
                self._unlearned.put((reason, named.get(task, "")))
        self._noted = failed
        self.wake()

    def _learn_failed(self, now: float) -> None:
        """A start the task actor could not make teaches the loop what a refused start did: a usage limit or a failure only a
        host change cures pauses the harness that start ran on, else, with none kept, the selected one."""
        while not self._unlearned.empty():
            reason, named = self._unlearned.get_nowait()
            self._note_limit(reason, now, named or self.selected_harness())
            self._note_halt(reason, now, named or self.selected_harness())

    def _refused_start(self, task: str, exc: StartFailedError, now: float, harness: str) -> bool:
        """Log and note a refused start; whether the refusal says the machine's sessions are full."""
        logger.warning("StarPulse scheduler: cannot start %s: %s", task, exc)
        self._note_limit(str(exc), now, harness)
        self._note_halt(str(exc), now, harness)
        full = sessions_full(str(exc))
        if full:
            self._note_full(now, str(exc))
        return full

    def _admission_off(self, now: float) -> str | None:
        """Why this tick admits nothing, or None; a gated-off tick logs no per-task decision, so this names the gate."""
        if not self._toggle.get():
            return "the switch is off"
        if self._quiet(now):
            return "inside quiet hours"
        if paused := self._opening_paused(now):
            return f"{paused} is paused"
        if not self._room():
            return "no account has room"
        return None

    def run_forever(self, stop: StopEvent) -> None:
        """Tick on each wanted event until `stop` is set, and when a deadline falls due: a start backoff or a
        credit pause ending. A capacity event samples first, so the session and review counts follow the event."""
        self._feed.wait_replayed()
        events = self._feed.follow_changes()
        self._events = events
        try:
            self._safely(self.tick)  # whatever waited before the loop began
            self.first_pass.set()
            while not stop.is_set():
                try:
                    kind, data = events.get(timeout=self._wait())
                except queue.Empty:
                    self._safely(self.tick)
                    continue
                woken = self.wants(kind, data)
                while True:  # a burst of events is one tick
                    try:
                        kind, data = events.get_nowait()
                    except queue.Empty:
                        break
                    woken = self.wants(kind, data) or woken
                if woken and not stop.is_set():  # `stop` wakes the loop to end it, not to pass again
                    self._safely(self._sampler.sample)
                    # its own sample's status is no news: it would wake it again
                    self._sampled_at = self._sampler.readings()[1]
                    if not stop.is_set():  # a sample on a busy host is long enough for `stop` to land in it
                        self._safely(self.tick)
        finally:
            self._events = None
            self._feed.unsubscribe(events)

    def _wait(self) -> float | None:
        try:
            return self._next_due(self._clock())
        except Exception:  # a failed read of the deadlines is retried on the next wait; it must not end the loop
            logger.exception("StarPulse scheduler: reading the next deadline failed")
            return DEADLINE_RETRY

    def _next_due(self, now: float) -> float | None:
        """Seconds to the earliest deadline the loop must wake for with no event, or None: the end of a
        sessions-full wait, a credit pause, or a started session's `STALE_S` without a move
        (`_gone` closes its run on that tick; an OTel record is no wanted event, so a session that died unclaimed wakes none).
        A move since the deadline was read only makes that tick find the run still at work, and the next call re-reads.
        A stale deadline that fell between two calls is due now when `_gone` would close its run, so the tick is not lost."""
        due = [self._full[1]] if self._full[1] > now else []
        due += [row["until"] for row in self._paused.values() if row["until"] > now]
        for task, run in list(self._running.items()):
            if not run.claimed:
                seen = self._session(task)
                stale = max(run.started_at, self._heard(task, seen)) + STALE_S + 1
                if stale > now:
                    due.append(stale)
                elif self._gone(task, run, self._open_agents(), now, self._waiting()):
                    due.append(now)
        return max(0.0, min(due) - now) if due else None

    def needs_operator(self) -> list[dict[str, str]]:
        """The tasks in the eligible lane that ask the operator for a decision, which admission never starts."""
        tasks = self._feed.scheduled_tasks()
        return [{"task": t["id"], "title": t["title"]} for t in tasks if t["state"] == self._lane and needs_operator(t)]

    def launching(self) -> list[dict[str, str]]:
        """The picks still in the eligible lane whose session is launching, oldest first: the task actor takes a pick's
        waiting row back once its start is answered or failed. One held for want of room names its `dimension` and
        launches nothing, and a pick that takes no `slot` is the actor's own start of an alert's owner task."""
        agents = self._open_agents()
        picks = [
            (row["at"], task)
            for task, row in self._waiting().items()
            if row["verb"] == "pick" and row["slot"] and not row["dimension"]
            if task in agents and agents[task]["state"] == self._lane
        ]
        return [{"task": task} for _, task in sorted(picks)]

    def in_flight(self) -> list[dict[str, Any]]:
        """Every live session holding an In Progress task, oldest first, for the `scheduler` query: the loop's runs, its
        stopped runs the sessions cap still counts (`_held_outside`, whatever their age), and the sessions it did not track (a stopped one included, within `STALE_S` of its last event), whose address is unknown (`url` is empty) and whose start is the harness machine's
        first move on the task, and the assignee sessions that wrote a transcript inside `STALE_S` with no harness machine row
        on the task, started when the task entered In Progress.

        Read from another thread than the loop's: `list(...)` takes one snapshot of the runs a tick may be changing.
        """
        sessions = []
        agents = self._open_agents()
        counted = self._held_outside(self._waiting())
        held = {task: run for task, run in list(self._parked.items()) if task in counted}
        for task, run in [*list(self._running.items()), *held.items()]:
            agent = agents.get(task)
            sessions.append(
                {
                    "task": task,
                    "title": agent["title"] if agent else task,
                    "model": (agent["model"] if agent else None) or "",
                    "started": run.started_at,
                    "url": run.session,
                }
            )
        outside = {task: found for task, found in self._outside().items() if task not in held}
        for task, found in outside.items():
            agent, seen = found["agent"], found["seen"]
            sessions.append(
                {
                    "task": task,
                    "title": agent["title"],
                    "model": agent["model"] or "",
                    "started": seen["trail"][0]["at"] if seen["trail"] else seen["active"],
                    "url": "",
                }
            )
        for task, (agent, written) in self._transcribed({**outside, **held}).items():
            sessions.append(
                {
                    "task": task,
                    "title": agent["title"],
                    "model": agent["model"] or "",
                    "started": agent["entered"] or written,
                    "url": "",
                }
            )
        return sorted(sessions, key=lambda session: session["started"])

    def _restore(self) -> None:
        """Load the in-flight runs, a stopped one marked, and the start times the last process saved; a missing or unreadable
        row is an empty set."""
        now = self._clock()
        agents = self._open_agents()
        inflight = self._state.inflight()
        waiting = (
            self._waiting() if inflight else frozenset[str]()
        )  # a fresh start reads no bucket the child may not reach
        for task, fields in inflight.items():
            if (run := _run_from(fields)) is None:
                continue
            if fields.get("stopped"):
                self._parked[task] = run
            elif self._still_queued(task, run, agents.get(task), waiting):
                self._queued[task] = run
            elif not self._gone(task, run, agents, now, waiting):
                self._running[task] = run
        self._starts = self._state.starts()
        names = sorted({*self._running, *self._queued, *self._parked})
        logger.info("StarPulse scheduler: restored %d in-flight: %s", len(names), ", ".join(names) or "none")

    def _remember(self) -> None:
        """Write start times first so a crash before the in-flight row still leaves the cooldown."""
        now = self._clock()
        self._starts = {
            task: at for task, at in self._starts.items() if task in self._running or now - at < START_COOLDOWN
        }
        self._starts = self._state.save_starts(self._starts)  # less each the task actor forgot
        self._state.save_inflight(
            {
                **{task: asdict(run) for task, run in [*self._queued.items(), *self._running.items()]},
                **{task: {**asdict(run), "stopped": True} for task, run in self._parked.items()},
            }
        )

    def _cooling(self, task: str, now: float) -> bool:
        started = self._starts.get(task)
        return started is not None and now - started < START_COOLDOWN

    def pauses(self) -> list[dict[str, Any]]:
        """Harnesses whose admission is paused until `until`, for the `scheduler` query."""
        self._drop_expired(self._clock())
        return [
            {"harness": name, "until": row["until"], "reason": row["reason"]}
            for name, row in sorted(self._paused.items())
        ]

    def _quiet(self, now: float) -> bool:
        """Whether `now` is inside the quiet hours, when the loop admits nothing and finishes and settles runs as ever."""
        quiet = self._quiet_hours()
        return quiet is not None and quiet.contains(now)

    def _safely(self, tick: Callable[..., object], **kwargs: Any) -> None:
        try:
            tick(**kwargs)
        except Exception:  # a failed pass is retried by the next event; it must not end the loop
            logger.exception("StarPulse scheduler: a pass failed")

    def _use(self) -> dict[str, float]:
        return {reading.name: reading.use for reading in self._sampler.readings()[0]}

    def _observe(self) -> None:
        """Raise each run's peak to how far the host's load now stands above where it began, shared among the runs."""
        use = self._use()
        for run in self._running.values():
            for name in _HOST:
                if name in use:
                    rise = max(0.0, use[name] - run.baseline.get(name, use[name])) / len(self._running)
                    run.peak[name] = max(run.peak.get(name, 0.0), rise)

    def _open_agents(self) -> dict[str, dict[str, Any]]:
        """Every open task by id: one read, where `feed.task` is a read-model query for each task asked of it."""
        return {agent["id"]: agent for agent in self._feed.scheduled_tasks()}

    def _finish(self, now: float, agents: Mapping[str, Mapping[str, Any]]) -> None:
        """Record each run whose task has left the eligible lane and In Progress, or whose session stopped with the task
        still there, and free its capacity. A pick whose start still waits is set aside until it is sent or withdrawn."""
        waiting = self._waiting() if self._running or self._queued else frozenset[str]()
        for task, run in list(self._queued.items()):
            if not self._still_queued(task, run, agents.get(task), waiting):
                self._running[task] = self._queued.pop(task)
        for task, run in list(self._running.items()):
            agent = agents.get(task)
            state = agent["state"] if agent else None
            machine = phase_machine(self._feed.machines, TASK_MACHINE, self._working)
            phase = self._feed.machine_task(machine, task) if machine else None
            waiting_role = self._feed.roles.meanings.get(Role.WAITING)
            if machine and phase and waits(self._feed.machines[machine], phase["state"], waiting_role):
                state = self._feed.roles.waiting  # whatever lane it still holds
            if state not in (self._lane, self._working):
                self._close(task, run, state or "closed", now)
                continue
            if self._still_queued(task, run, agent, waiting):
                self._queued[task] = self._running.pop(task)
                continue
            if self._gone(task, run, agents, now, waiting):
                if not run.claimed:
                    self._end(task)
                self._close(task, run, SESSION_GONE, now)
                continue
            seen = self._session(task)
            if seen is not None and seen["state"] == "stopped":
                self._hold(task)
                self._close(task, run, SESSION_ENDED, now)

    def _close(self, task: str, run: _Run, outcome: str, now: float) -> None:
        del self._running[task]
        if outcome == SESSION_ENDED:
            self._parked[task] = run
        else:
            self._parked.pop(task, None)
        self._remember()
        self._runs.observe(run.tier, run.points, outcome, now - run.started_at, run.peak)

    def _counted(self, task: str) -> bool:
        """Whether the sampler already counts the task's session: its harness machine is active."""
        seen = self._session(task)
        return seen is not None and seen["state"] == "active"

    def readings(self, harness: str = "") -> list[Reading]:
        """The sampler's readings with the demand of each run the sampler does not yet count added; none without a sample.

        The sessions dimension is one harness's, `harness` or else the one a pick opens on: its own in-flight count and the
        slots spoken for against its session cap.
        """
        readings, _ = self._sampler.readings()
        if not readings:
            self._sampler.sample()
            readings, _ = self._sampler.readings()
        taken: dict[str, float] = {}
        held = {task: run.demand for task, run in list(self._running.items())}  # the loop thread changes it
        for task, needs in held.items():
            if not self._counted(task):
                for name, need in needs.items():
                    if name == Dimension.SESSIONS:
                        continue  # sessions is one harness's own count, below
                    taken[name] = taken.get(name, 0.0) + need
        harness = harness or self._opening_harness()
        sessions_use = self._sessions_used().get(harness, 0.0) + self._spoken_for(harness)
        sessions_limit = self._policy.session_limit(harness)
        out: list[Reading] = []
        for reading in readings:
            if reading.name == Dimension.SESSIONS:
                out.append(replace(reading, use=sessions_use, limit=sessions_limit, waiting=self._waiting_on(harness)))
            else:
                out.append(replace(reading, use=reading.use + taken.get(reading.name, 0.0)))
        return out

    def _decide(
        self,
        readings: list[Reading],
        skipped: set[str],
        log: bool = True,
        progress: Mapping[str, tuple[int, int]] | None = None,
    ) -> tuple[list[dict[str, Any]], list[Decision]]:
        """The open tasks with the running, `skipped` and merged ones unworkable, and `decide`'s verdict on them over
        `readings`, for the eligible lane."""
        now = self._clock()
        cooling = {task for task in self._starts if self._cooling(task, now)}
        held = set(self._running) | skipped | cooling | self._held | self._resident()
        held |= self._waiting().keys()
        done = self._feed.roles.resting_end  # the feed keeps today's finished tasks, which hold no place in the order
        tasks = [self._candidate(agent, held) for agent in self._feed.scheduled_tasks() if agent["state"] != done]
        decisions = decide(
            tasks,
            self._lane,
            readings,
            self._policy,
            log=log,
            progress=self._feed.milestone_progress() if progress is None else progress,
            refusals_logged=self._refusals_logged,
            incidents=self._feed.open_incidents(),
        )
        if log:
            self._count(decisions)
        return tasks, decisions

    def _resident(self) -> set[str]:
        """The eligible-lane tasks a live session still holds: a park wake returns a Waiting task to Ready while the
        session that was parked runs on, and a second session would work the same branch beside it. Only `active` counts:
        a `stopped` session on a Ready task is one that ended its turn, which the start cooldown already covers."""
        eligible = {agent["id"] for agent in self._feed.scheduled_tasks() if agent["state"] == self._lane}
        recent = self._feed.machine_tasks(
            HARNESS.name, since=self._clock() - STALE_S
        )  # one indexed read, not one per task
        return {seen["id"] for seen in recent if seen["id"] in eligible and seen["state"] == "active"}

    def _live(self) -> set[str]:
        """The In Progress tasks a session outside `_running` holds: one the harness or its transcript shows at work."""
        outside = self._outside()
        return {*outside, *self._transcribed(outside)}

    def _candidate(self, task: dict[str, Any], held: set[str]) -> dict[str, Any]:
        """`task` as `decide` sees it: unworkable when held or delivered."""
        return {**task, "workable": False} if task["id"] in held or self._delivered(task) else task

    def _delivered(self, agent: Mapping[str, Any]) -> bool:
        """Whether the eligible task's own pull request has merged: its work is done, so a session would only close it."""
        return agent["state"] == self._lane and agent["workable"] and self._merged(agent)

    def _count(self, decisions: list[Decision]) -> None:
        """Add this pass's verdicts to the store's tally, which the server's `/metrics` reads."""
        counts = Counter("admitted" if decision.admitted else "refused" for decision in decisions)
        if counts:
            tally = Counter(self._kept_state(TALLY_KEY) or {})
            tally.update(counts)
            self._keep_state(TALLY_KEY, dict(tally))
            gates = Counter(f"{gate}/{verdict}" for decision in decisions for gate, verdict in gate_verdicts(decision))
            gate_tally = Counter(self._kept_state(GATE_TALLY_KEY) or {})
            gate_tally.update(gates)
            self._keep_state(GATE_TALLY_KEY, dict(gate_tally))

    def blocks(self) -> list[dict[str, Any]]:
        """Every gate holding admission back now, each with its use and limit: every dimension the top task overfits, and
        `start-limit` with its refusal count while the starter's limit is full. Empty before the first sample."""
        return self.outlook()[1]

    def outlook(self) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
        """The next pick and `blocks` from one admission decision, as the `scheduler` query reads both.

        The next pick is the task the next pass would start, or, when none fits, the top-ranked one and the dimension it
        waits on. It decides over the sampler's last reading without sampling and logs nothing; None before the first
        sample or with no workable task in the eligible lane. It does not depend on the switch; inside quiet hours the
        top task waits for them, whatever room the host has, and with no account that has room it waits for one.
        """
        if not self._sampler.readings()[0]:
            return None, self._block_rows([], (), self._clock())
        readings = self.readings()
        tasks, decisions = self._decide(readings, set(), log=False)
        blocks = self._block_rows(readings, decisions[0].overfit if decisions else (), self._clock())
        return (self._pick(tasks, decisions[0]) if decisions else self._delivered_pick()), blocks

    def _delivered_pick(self) -> dict[str, Any] | None:
        """With no workable task, the first eligible one whose own pull request merged, named for why it never starts."""
        for agent in self._feed.scheduled_tasks():
            if self._delivered(agent):
                return {
                    "task": agent["id"],
                    "title": agent["title"],
                    "verdict": Verdict.WAITS,
                    "reason": DELIVERED,
                    "priority": self._policy.priority_of(agent)[0],
                }
        return None

    def _pick(self, tasks: list[dict[str, Any]], top: Decision) -> dict[str, Any]:
        agent = next(a for a in tasks if a["id"] == top.task)
        now = self._clock()
        pause = self._opening_paused(now)
        full = self._full[1] > now
        roomless = not self._room()
        waits = not top.admitted or self._quiet(now) or pause is not None or full or roomless
        if not top.admitted:
            reason = top.blocked_by
        elif self._quiet(now):
            reason = "quiet hours"
        elif pause is not None:
            reason = f"{pause} {self._paused[pause]['reason']}"
        elif full:
            reason = START_LIMIT
        elif roomless:
            reason = "no account has room"
        else:
            reason = "goes next"
        return {
            "task": top.task,
            "title": agent["title"],
            "verdict": Verdict.WAITS if waits else Verdict.STARTING,
            "reason": reason,
            "priority": top.priority,
        }

    def gate_history(self, limit: int = GATE_HISTORY_MAX) -> list[dict[str, Any]]:
        """The last `limit` rows of gate readings and block reasons, oldest first, kept in the `state` bucket."""
        raw = self._kept_state(GATE_HISTORY_KEY)
        rows = [row for row in raw if isinstance(row, dict)] if isinstance(raw, list) else []
        return rows[-limit:]

    def _block_rows(self, readings: list[Reading], overfit: tuple[str, ...], now: float) -> list[dict[str, Any]]:
        by_name = {reading.name: reading for reading in readings}
        rows: list[dict[str, Any]] = [
            {"name": name, "use": by_name[name].use, "limit": by_name[name].limit}
            | ({"waiting": by_name[name].waiting} if by_name[name].waiting else {})
            for name in overfit
            if name in by_name
        ]
        if self._full[1] > now:
            use, limit = self._full_counts
            rows.append({"name": START_LIMIT, "use": float(use), "limit": float(limit), "count": self._full[0]})
        return rows

    def _record(self, now: float, readings: list[Reading], overfit: tuple[str, ...]) -> None:
        """Keep a row of this pass's readings and block reasons when the reasons changed or `GATE_HISTORY_EVERY` passed."""
        rows = self._block_rows(readings, overfit, now)
        history = self.gate_history()
        if history and now - history[-1]["at"] < GATE_HISTORY_EVERY:
            if [row["name"] for row in history[-1]["blockedBy"]] == [row["name"] for row in rows]:
                return
        dimensions = [{"name": r.name, "use": r.use, "limit": r.limit} for r in readings]
        history.append({"at": now, "dimensions": dimensions, "blockedBy": rows})
        self._keep_state(GATE_HISTORY_KEY, history[-GATE_HISTORY_MAX:])

    def _admit(self, now: float) -> list[str]:
        started: list[str] = []
        if self._full[1] > now:  # the session limit is full: every start would be refused
            readings = self.readings()
            decisions = self._decide(readings, set(), log=False)[1]
            self._record(now, readings, decisions[0].overfit if decisions else ())
            return started
        readings = self.readings()
        if (slots := next((r for r in readings if r.name == Dimension.SESSIONS and r.full), None)) is not None:
            # every slot is taken: pricing the Ready queue would only refuse it, so wait for a session to end
            if not self._slots_logged:
                logger.info("StarPulse scheduler: admission skipped: sessions full (%g of %g)", slots.use, slots.limit)
            self._slots_logged = True
            self._record(now, readings, (Dimension.SESSIONS,))
            self._blocked = True
            return started
        self._slots_logged = False
        last: tuple[list[Reading], list[Decision]] | None = None
        skipped = set(start_requests.failed(self._bucket))  # the task actor parks these
        progress = self._feed.milestone_progress()  # once a pass, however many it starts
        while readings := self.readings():
            tasks, decisions = self._decide(readings, skipped, progress=progress)
            last = (readings, decisions)
            if (picked := next((d for d in decisions if d.admitted), None)) is None:
                break
            agent = next(a for a in tasks if a["id"] == picked.task)
            harness = self._opening_harness()
            # kept before the start, so a restart while its session still launches finds the task cooling
            self._starts[picked.task] = now
            self._remember()
            try:
                session = self._start(picked.task, harness=harness)
            except StartFailedError as exc:
                # an answered failure left nothing running; an unanswered one may still be launching, and a held task
                # cools too, since its next session would only be stopped again
                if not (exc.unanswered or start_requests.held_elsewhere(str(exc))):
                    self._starts.pop(picked.task)
                    self._remember()
                if self._refused_start(picked.task, exc, now, harness):
                    break
                if self._opening_paused(now):
                    break
                skipped.add(picked.task)
                if not (start_requests.transient(str(exc)) or start_requests.refused_finished(str(exc))):
                    start_requests.fail(self._bucket, picked.task, str(exc), exc.board_fault)
                continue
            finally:  # a start writes the task's waiting row, which the rest of this pass counts a slot for
                self._pass.reads.pop("waiting", None)
            self._began(picked, agent, session, harness, now)
            started.append(picked.task)
        if last is not None:
            readings, decisions = last
            self._record(now, readings, decisions[0].overfit if decisions else ())
            self._blocked = not any(d.admitted for d in decisions) and bool(decisions and decisions[0].overfit)
        return started

    def _began(self, picked: Decision, agent: Mapping[str, Any], session: str, harness: str, now: float) -> None:
        self._full = (0, 0.0)
        self._running[picked.task] = _Run(
            session,
            tier_of(agent),
            points(agent),
            now,
            picked.demand,
            self._use(),
            harness=harness,
            handed=not session,
        )
        self._remember()
        logger.info("StarPulse scheduler: picked %s%s", picked.task, f", started at {session}" if session else "")

    def _hold(self, task: str) -> None:
        self._held.add(task)
        self._save_held()

    def _revive(self, now: float, agents: Mapping[str, Mapping[str, Any]]) -> None:
        """A held task whose harness is active again is the same run, not a new admission."""
        revived = False
        for task in list(self._held):
            seen = self._session(task)
            if seen is None or seen["state"] != "active":
                continue
            self._held.discard(task)
            revived = True
            if task not in self._running:
                parked = self._parked.pop(task, None)
                self._running[task] = parked if parked is not None else self._stub(task, now, agents)
        if revived:
            self._save_held()
            self._remember()

    def _stub(self, task: str, now: float, agents: Mapping[str, Mapping[str, Any]]) -> _Run:
        agent = agents.get(task) or {"labels": (), "model": ""}
        return _Run(
            "",
            tier_of(agent),
            points(agent),
            now,
            demand(agent, self._policy),
            self._use(),
            harness=self.selected_harness(),
        )

    def _release(self, now: float, agents: Mapping[str, Mapping[str, Any]]) -> None:
        """Drop a hold once the task leaves Ready and In Progress, or once it is Ready and its stopped run has cooled:
        a person or the sweep moved it, or the cooldown that guards a restart has passed."""
        kept = set()
        for task in self._held:
            agent = agents.get(task)
            if agent is None:
                continue
            if agent["state"] == self._working or (agent["state"] == self._lane and self._cooling(task, now)):
                kept.add(task)
        released = self._held - kept
        if not released:
            return
        for task in released:
            self._starts.pop(task, None)
            self._parked.pop(task, None)
        self._held = kept
        self._save_held()
        self._remember()

    def _note_limit(self, text: str, now: float, harness: str) -> None:
        resume = usage_until(text, now)
        if resume is None:
            return
        record(
            self._log,
            "usage_limit",
            self._paused.get(harness, {}).get("until"),
            resume,
            harness=harness,
            selected=harness == self.selected_harness(),
        )
        self._paused[harness] = {"until": resume, "reason": USAGE_LIMIT}
        self._save_pauses()

    def _note_halt(self, text: str, now: float, harness: str) -> None:
        """Halt admission for `harness` on a failure only a host change cures, raising it once for the whole halt."""
        if not permanent(text) or harness in self._paused:
            return
        self._paused[harness] = {"until": now + START_HALT, "reason": f"start halted: {text}"}
        self._save_pauses()
        logger.error("StarPulse scheduler: admission for %s halted for %d minutes: %s", harness, START_HALT // 60, text)

    def _note_full(self, now: float, text: str) -> None:
        refusals = self._full[0] + 1
        self._blocked = True
        self._full_counts = session_counts(text) or self._full_counts
        self._full = (
            refusals,
            now + min(START_BACKOFF * 2 ** min(refusals - 1, BACKOFF_EXPONENT_MAX), SESSIONS_FULL_BACKOFF_MAX),
        )

    def _opening_paused(self, now: float) -> str | None:
        """The harness a pick opens on when its credit pause is still live; other harnesses keep admitting."""
        self._drop_expired(now)
        harness = self._opening_harness()
        return harness if harness in self._paused else None

    def _drop_expired(self, now: float) -> None:
        live = {name: row for name, row in self._paused.items() if row["until"] > now}
        if live != self._paused:
            self._paused = live
            self._save_pauses()

    def _load_held(self) -> set[str]:
        raw = self._kept_state(HELD_KEY)
        if not isinstance(raw, list):
            return set()
        return {item for item in raw if isinstance(item, str)}

    def _load_pauses(self) -> dict[str, dict[str, Any]]:
        return holds_of(self._kept_state(HARNESS_HOLDS_KEY))

    def _save_held(self) -> None:
        self._keep_state(HELD_KEY, sorted(self._held))

    def _save_pauses(self) -> None:
        self._keep_state(HARNESS_HOLDS_KEY, self._paused)

    def _kept_state(self, key: str) -> Any:
        """The state the loop keeps under `key`: it alone writes these, so the store is read once and the last write kept."""
        if key in self._kept:
            return self._kept[key]
        try:
            self._kept[key] = load(self._bucket, key)
        except Exception:  # an unreadable store holds nothing back
            logger.exception("StarPulse scheduler: cannot read %s", key)
            return None
        return self._kept[key]

    def _keep_state(self, key: str, value: Any) -> None:
        self._kept[key] = value
        try:
            keep(self._bucket, key, value)
        except Exception:  # a failed write must not stop the loop
            logger.exception("StarPulse scheduler: cannot write %s", key)
