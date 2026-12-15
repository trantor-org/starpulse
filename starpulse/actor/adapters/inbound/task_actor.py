"""The task actor: a task advances itself on the facts its lane waits on.

A machine state's `waits` name a fact kind and the event that leaves the state when the fact holds
(`machine_definition.WAIT_FACTS`). The actor keeps a `PR -> tasks` and a `task -> dependents` index, so one change
touches only the tasks naming it, and when a task's pull request state, its own lane or a dependency's changes it
re-derives that task's waits and writes the first that holds through the board's task editor as `starpulse/task-actor`.
The actor reads the board's rules and the machine's guards as facts first (`Board.judge`) and skips a move one does not
hold; the board writer accepts every move it makes. A move so refused is logged and counted, and not tried again until the
task's facts change: the board reads its rules and guards at start, and one that stopped refusing changes no fact of
the task, so no settled digest is kept for a task with a refused move, and a refused phase exit is not marked sent, so
the next start sends it. A move the board refuses by a rule or guard (a Definition of Done item left open, a declared guard on a release to Ready)
tells the task's holder when its session is alive: the refusal is commented on the task (`Held from Done: <reason>`,
`Review refused: <reason>`, else `Move refused: <reason>`) and woken to the holder once per reason and pull request head, and the move is
tried again when the task's record or its pull request changes. With no live holder the task goes to Needs attention
with the refusal. Any other refusal is a failed action and goes to Needs attention too.

An effect of a move (release or tell the holder, request a start, pin a dispatch, close a milestone) is named on the row
that moves the task (`actor/model/effects.py`); the one write runs the names it is given and knows no lane.

Every fact a move waits on reaches the actor as an entry of its durable consumer (`readers.TASK_ACTOR`), inserted by the
write that made the change and acked once handled. A start derives no task: it indexes the open tasks, arms their
deadlines from their rows and sends the phase exits and resumes they are owed, then handles what it missed as the
consumer delivers it again.

A lifecycle machine whose phase state links a skill machine with `exits` (`submachines[].exits`) advances that phase
too: when the skill machine reaches an exit state the actor calls `advance(machine, task, event)` with the exit's event,
once per visit to the phase, and only for the skill machine the task's current phase links. A link that lists `routes`
(phase state to event) sends instead the event for the phase that follows it in the `sequences` entry of the task's
kind, else its type (`decide` for a decide task, `default` for a type it does not name), when one is listed; the exit's own event serves every other sequence.
The Board's phase is a task's lane, and its links count only when the actor writes every event they exit on; a skill placement from before the task entered
the lane is the last visit's and advances nothing. A phase that precedes the delivery phase (`delivery_phase`) is also
left for it once a delivery run starts (`DELIVER_STARTED`) after the task entered the phase, and a working task the
phase machine places nowhere, or finished with before the task's work began, is in that machine's initial phase.

A Waiting task parked on event subjects (the `kind: event` entries of its Start Criteria) is released by the first
event of any of them: the actor keeps a `subject -> tasks` index, `event_seen(subject)` is the follower's call for each
machine event the bridge names, and a task parking on a subject asks `latest(subject, since)` whether its last event happened since the
park, so an event racing the park releases at once; a wait met before the park releases only for a subject whose entry says `accept_met: true`. No evaluator is polled.

Nothing derives a lane on a period. A task moves when a fact its lane watches changes: its own record, a dependency's
lane or checked criteria, a pull request, an event it waits on, or its deadline. Each derivation of a task in a lane that
waits on `deps_done` comments once, as `Flagged in Waiting: <reason>`, when a dependency nothing will finish (the board
holds no such task). A dependency Done or Archived is met.

This module wires the actor. Each concern is a `task_actor_<concern>` sibling holding its methods and the state only
it reads; what two concerns read is in `task_actor_shared` or set up here.
"""

import queue
import threading
import time
from collections import deque
from collections.abc import Callable, Collection, Mapping, Sequence
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Literal

from starpulse.actor.adapters.inbound.actor_metrics import ActorMetrics
from starpulse.actor.adapters.inbound.task_actor_deadlines import DeadlinesMixin
from starpulse.actor.adapters.inbound.task_actor_derive import DeriveMixin
from starpulse.actor.adapters.inbound.task_actor_dispatch import DispatchMixin
from starpulse.actor.adapters.inbound.task_actor_effects import EffectsMixin
from starpulse.actor.adapters.inbound.task_actor_endings import EndingsMixin
from starpulse.actor.adapters.inbound.task_actor_faults import FaultsMixin
from starpulse.actor.adapters.inbound.task_actor_holder_idle import HolderIdleMixin
from starpulse.actor.adapters.inbound.task_actor_incident import IncidentMixin
from starpulse.actor.adapters.inbound.task_actor_metrics import MetricsMixin
from starpulse.actor.adapters.inbound.task_actor_notices import NoticesMixin
from starpulse.actor.adapters.inbound.task_actor_phases import PhasesMixin
from starpulse.actor.adapters.inbound.task_actor_pull_reads import PullReadsMixin
from starpulse.actor.adapters.inbound.task_actor_queries import QueriesMixin
from starpulse.actor.adapters.inbound.task_actor_records import RecordsMixin
from starpulse.actor.adapters.inbound.task_actor_restart import RestartMixin
from starpulse.actor.adapters.inbound.task_actor_session_rows import SessionRowsMixin
from starpulse.actor.adapters.inbound.task_actor_shared import ACTOR, BOARD
from starpulse.actor.adapters.inbound.task_actor_start import StartMixin
from starpulse.actor.adapters.inbound.task_actor_startup import StartupMixin
from starpulse.actor.adapters.inbound.task_actor_until_event import UntilEventMixin
from starpulse.actor.adapters.inbound.task_actor_write import WriteMixin
from starpulse.actor.adapters.inbound.task_facts import ActorFacts
from starpulse.actor.adapters.inbound.timed_lock import TimedLock
from starpulse.actor.model.derivation import ATTENTION_QUESTION, SessionEvent, StartFailure
from starpulse.board.adapters.lane_requests import LaneRequests
from starpulse.board.model.bindings import Watches
from starpulse.board.model.board_feed import BoardFeed
from starpulse.board.model.writes import Written
from starpulse.event_log.bucket import Bucket
from starpulse.event_log.deadlines import Deadlines
from starpulse.event_log.incident_scope import Reach
from starpulse.event_log.wake import StopEvent
from starpulse.pulls.adapters.inbound.pull_reader import PullReader
from starpulse.pulls.adapters.inbound.task_memory import TaskMemory
from starpulse.pulls.adapters.inbound.unblock import PinGate
from starpulse.pulls.model.pins import LiveBuild, Pins, Repo

if TYPE_CHECKING:  # annotation only
    from starpulse.event_log.event_log import EventLog
    from starpulse.pulls.adapters.inbound.policy_actions import PolicyActions
    from starpulse.pulls.adapters.outbound.pulls import PullStore
    from starpulse.sessions.capacity import Capacity

__all__ = ["ACTOR", "ATTENTION_QUESTION", "TaskActor", "guards_of", "moves_of"]
#: The `idle` the actor answers itself: it confirms, nudges and resumes a holder in process, and wakes a released task.
IN_PROCESS = "in-process"
#: Most closed-lane ends running at once: each waits for its session to exit, and a reap is a process tree inside the
#: caps its hook runs under.
_ENDERS = 4


def _ignore(*_args: str) -> None:
    return None


def _exit_links(machines: Mapping[str, Mapping[str, Any]]) -> dict[str, list[Mapping[str, Any]]]:
    """Each lifecycle machine's links that exit on a skill machine's state: `{machine: [link]}`.

    The Board's links count only when the actor writes every event they exit on: another writer's exit (an agent's
    `review`, `park`) is that writer's to send, and sending it here would move the lane twice.
    """
    found = {
        name: [link for link in drawn.get("submachines", ()) if link.get("exits") and _written_here(name, drawn, link)]
        for name, drawn in machines.items()
    }
    return {name: links for name, links in found.items() if links}


def _written_here(name: str, drawn: Mapping[str, Any], link: Mapping[str, Any]) -> bool:
    """Whether the link may be sent by the actor: any link of a phase machine, a Board link whose exits it writes."""
    if name != BOARD:
        return True
    writers = drawn.get("writers", {})
    return all(ACTOR in (writer["actor"] for writer in writers.get(event, ())) for event in link["exits"].values())


def _unheld(_task: str, _session: str | None) -> None:
    pass


def moves_of(machine: Mapping[str, Any]) -> dict[tuple[str, str], str]:
    """`{(lane, event): target lane}` for the transitions of a drawn machine (`snapshot.describe`), and the same moves
    under `(lane, "<event>:<target>")`, which tells an event that leads to several lanes which one a request names."""
    moves = {(move["source"], move["event"]): move["target"] for move in machine["transitions"]}
    return moves | {
        (move["source"], f"{move['event']}:{move['target']}"): move["target"] for move in machine["transitions"]
    }


def guards_of(machine: Mapping[str, Any]) -> dict[tuple[str, str], Mapping[str, Any]]:
    """`{(lane, event): {"if", "unless"}}` for the transitions of a drawn machine that declare a guard on the event's facts."""
    return {
        (move["source"], move["event"]): {"if": move["guard"]["if"], "unless": move["guard"]["unless"]}
        for move in machine["transitions"]
        if "guard" in move
    }


class TaskActor(
    MetricsMixin,
    QueriesMixin,
    StartupMixin,
    RecordsMixin,
    UntilEventMixin,
    PhasesMixin,
    PullReadsMixin,
    DeriveMixin,
    DeadlinesMixin,
    SessionRowsMixin,
    EndingsMixin,
    RestartMixin,
    HolderIdleMixin,
    StartMixin,
    DispatchMixin,
    IncidentMixin,
    WriteMixin,
    EffectsMixin,
    FaultsMixin,
    NoticesMixin,
):
    """Moves each open task whose lane waits on a fact that holds, once per change of that fact.

    `waits` is `{lane: {fact kind: event}}` (`Compiled.waits`) and `moves` is `{(lane, event): target lane}`, from the
    Board machine's transitions. `edit` is the board's task editor. `repos`, `pin_rule` and `pins` are the `[release]`
    pin-bump rule (`unblock.PinGate`): a dependency in a pinned repository is merged on the parent's pin bump.
    `judge` is what the board's rules say of a move (`Board.judge`): the board writer lets every move of the actor
    land, so the actor reads a refusal there first and skips a move the rules hold back.
    `latest(subject, since)` says whether an event subject's last event happened at or after `since` (None: none has). `read` is the
    board's task reader (`Board.read`).
    `unfinished` is the work a task whose pull requests merged still has (`Board.unfinished`). `main_green` is the SHA of main's latest passed Validate (None: none passed, or no source),
    and `owner_source` the `source` prefix of the tasks that pass closes while nothing waits on them (empty: none).
    """

    def __init__(
        self,
        feed: BoardFeed,
        store: PullStore,
        edit: Callable[..., Written],
        waits: Mapping[str, Mapping[str, str]],
        moves: Mapping[tuple[str, str], str],
        judge: Callable[..., Written],
        repos: Sequence[Repo] = (),
        pin_rule: str | None = None,
        pins: Pins | None = None,
        board_repo: str | None = None,
        clock: Callable[[], float] = time.monotonic,
        wall: Callable[[], float] = time.time,
        latest: Callable[[str, float], bool] | None = None,
        latest_sha: Callable[[str], str | None] | None = None,
        cite: Callable[[str, str, Sequence[str]], None] = lambda _task, _uuid, _refs: None,
        answer_link: Callable[[Mapping[str, Any]], tuple[str, str, dict[str, Any]]] | None = None,
        answer_start: Callable[[Mapping[str, Any]], tuple[str, str, dict[str, Any]]] | None = None,
        answered: Callable[[str, dict[str, Any]], None] = lambda _event_id, _fields: None,
        alive: Callable[[str], bool] = lambda _task: False,
        live: LiveBuild | None = None,
        advance: Callable[[str, str, str], bool | None] | None = None,
        read: Callable[[str], Mapping[str, Any] | None] = lambda _task: None,
        memories: Callable[[], Mapping[str, Mapping[str, Any]]] | None = None,
        idle: Callable[[str, str], None] | Literal["in-process"] | None = None,
        resume: Callable[..., None] | None = None,
        end: Callable[[str, str], bool] | None = None,
        end_lanes: Collection[str] = frozenset(),
        session_gone: Callable[[str], bool] = lambda _session: False,
        background: Callable[[str], bool] = lambda _task: False,
        sequences: Mapping[str, Sequence[str]] = MappingProxyType({}),
        awaits: Sequence[str] = (),
        unfinished: Callable[[str], Sequence[str]] = lambda _task: (),
        submodules: Callable[[], Sequence[tuple[str, str]]] | None = None,
        log: EventLog | None = None,
        state: Bucket | None = None,
        requests: LaneRequests | None = None,
        capacity: Capacity | None = None,
        launch: Callable[[str], object] | None = None,
        session_start: Callable[..., None] | None = None,
        main_green: Callable[[], str | None] | None = None,
        owner_source: str = "",
        started: Callable[[str], bool] = lambda _task: False,
        hold: Callable[[str, str | None], None] = _unheld,
        mergeable: Callable[[str, int], str | None] = lambda _repo, _number: None,
        head: Callable[[str, int], str | None] | None = None,
        live_pull: Callable[[str, int], Mapping[str, Any]] | None = None,
        live_ended: Callable[[str, int], Mapping[str, Any]] | None = None,
        conflicts: Callable[[dict[str, Any], str, str], None] = lambda _record, _answer, _tip: None,
        checks: Callable[[dict[str, Any]], None] | None = None,
        publish: Callable[[str, bytes], None] | None = None,
        incidents: Mapping[str, Reach] = MappingProxyType({}),
        create: Callable[[str, str], str | None] | None = None,
        remember: Callable[[Mapping[str, Mapping[str, Any]]], Mapping[str, Written]] | None = None,
        policy: PolicyActions | None = None,
        deployed: str = "",
        guards: Mapping[tuple[str, str], Mapping[str, Any]] = MappingProxyType({}),
        archive_milestone: Callable[[str], Written] | None = None,
    ) -> None:
        #: Archives a milestone the move of its last open task to Done closed.
        self._archive_milestone = archive_milestone
        #: Carries out the actions of the policy bindings a moment matches; None carries out none.
        self._policy = policy
        #: The tries of each task's write the board refused as locked, whose next try waits off the lock.
        self._lock_tries: dict[str, int] = {}
        #: The resume or restart each task's `retry:` deadline runs again (`_resume`).
        self._retrying: dict[str, Callable[[], None]] = {}
        #: Stores the `holds` link of a session to a task, or with None removes it: the assignee renders that link.
        self._hold = hold
        self._read = read
        self._idle = self._holder_wake if idle == IN_PROCESS else idle
        #: Ends a task's holder session once idle (`[bridge] end`), and the lanes where a task's session is ended.
        self._end = end
        self._end_lanes = end_lanes
        #: Whether a session's process no longer runs, given its id; a name that is no session is never gone.
        self._session_gone = session_gone
        #: The end lane each task's session was last ended for on its entry, by the lane event or the board's read of
        #: the move, whichever came first: the other is the same entry.
        self._entered_end: dict[str, str] = {}
        #: The closed-lane tasks with a session stop's end waiting to run: the burst of stops of one busy turn queues one.
        self._stop_ends: set[str] = set()
        #: The ends waiting for a thread that runs them: an end waits for its reap for seconds to minutes, so it never
        #: holds a hook thread, and a burst of ends queues here rather than in processes. One task's ends run in turn.
        self._ends: queue.SimpleQueue[Callable[[], None] | None] = queue.SimpleQueue()
        self._enders: list[threading.Thread] = []
        self._memories = memories
        self._memory = TaskMemory(
            read, lambda name, memory: self._edit_retrying(name, {"actorMemory": memory}, ""), remember
        )
        self._unfinished = unfinished
        #: The parent's declared `(name, path)` submodules: with them and `board_repo`, a task citing pull requests has its
        #: unfinished work answered here, never by `unfinished`.
        self._submodules = submodules
        #: Each non-Board machine's links that exit on a skill machine's state, when there is somewhere to send the exit.
        self._links = _exit_links(feed.machines) if advance else {}
        self._feed = feed
        self._init_metrics()
        self._init_startup()
        self._init_records()
        self._init_until_event(pins, board_repo, latest, latest_sha)
        self._init_phases(advance, sequences)
        self._init_pull_reads(store, awaits, owner_source, live_pull)
        self._init_derive(started, deployed)
        self._init_session_rows()
        self._init_endings()
        self._init_holder_idle(resume, background, log, requests)
        self._init_start(alive)
        self._init_dispatch(answer_link, answer_start, answered)
        self._init_incident(cite, publish, incidents, create)
        attention = (
            feed.roles.attention
        )  # the guards of the exits the actor judges before it writes are those of its lane
        self._init_write(edit, judge, {edge: guard for edge, guard in guards.items() if edge[0] == attention})
        self._init_notices()
        self._store = store
        #: The board's watches, which a policy write replaces; the actor derives on the copy `_adopt` took of them.
        self._watches = waits
        #: The lane that waits on a pull request's end, whatever the board names it.
        self._review = feed.roles.review
        self._moves = moves
        self._clock = clock
        #: Epoch seconds, which a task's `entered` and `expect_by` are in; `clock` is monotonic and has no date.
        self._wall = wall
        #: The holders last seen at work by the raw tail, not the read model, whose fold can lag a settle the tail reads;
        #: only the index, before the tail is read, seeds it from the harness row (`_mid_turn`).
        self._awake: set[str] = set()
        #: The tasks whose session last reported work of its own (`_AT_WORK`), so a failed start parks none of them.
        self._at_work: set[str] = set()
        #: The tasks holding the ask of a failed start (`start_ask`), so only their sessions' events read the board for it.
        self._start_asked: set[str] = set()
        #: The tasks whose holder is mid-turn: at work since its last settle or end. A reply exported mid-turn stops the
        #: session without ending its turn, so unlike `_awake` a stop changes nothing here.
        self._turns_open: set[str] = set()
        self._admitted: set[str] = set()  # released tasks the room guard admitted, whose move `_release` follows
        #: The tasks whose holder settled while the board could not read the task, which no memory can be kept on: the
        #: next derivation that reads one settles it again, as its holder may never settle again. An archived task is
        #: never one: no derivation reads it, and each move of its kept session would end that session again.
        #: When each timed task's deadline falls, if still ahead; a fired one derives its task again.
        self._deadlines = Deadlines(self._derive_overdue, clock=wall)
        self._halted: StopEvent | None = None
        #: The live reads of a pull request's facts, and the bound of each await on one: a head's checks, a base push's
        #: mergeability. The actor asks it, and gets a value or nothing.
        #: The actor's series: refusals, latencies, derivations, touches, reads and the gauges `publish` sets.
        self.metrics = ActorMetrics()
        self.reads = PullReader(
            store,
            checks=checks,
            mergeable=mergeable,
            live_head=head,
            live_pull=live_ended,
            main_green=main_green,
            clock=lambda: self._clock(),  # a test swaps the actor's clock
            wall=lambda: self._wall(),
            hand_in=self._hand_in,
            arm=self._deadlines.arm,
            cancel=self._deadlines.cancel,
            later=self._retry_after,
            derive_main=self._derive_main_readers,
            read_failed=lambda read: self.metrics.read_errors.labels(read).inc(),
            await_missed=lambda wait: self.metrics.await_misses.labels(wait).inc(),
            heard=conflicts,
        )
        self._dates: dict[str, tuple[str, ...]] = {}
        #: The in-process wakes of a release and a send-back; any other `idle` wakes no one.
        self._released = self._wake_released if idle == IN_PROCESS else _ignore
        self._returned = self._wake_nudge if idle == IN_PROCESS else _ignore
        #: The subjects of each gated task's gate that an event, or a last event at its park, has announced.
        self._heard: dict[str, set[str]] = {}
        self._gate = PinGate(feed, store, repos, pin_rule, pins, live)
        self._port = ActorFacts(self)
        self._lock = TimedLock(clock, self.metrics.lock_hold, self.metrics.lock_blocked)
        #: Each open task's lane, dependencies and pull requests as the actor last saw them.
        self._seen: dict[str, tuple[str, tuple[str, ...], tuple[str, ...], tuple[bool, ...]]] = {}
        self._by_pr: dict[str, set[str]] = {}
        self._log = log
        #: The `state` bucket the starts, stops and incident requests other contexts hand the actor are kept in.
        self._state = state
        self._capacity, self._launch, self._session_start = capacity, launch, session_start
        self._room_armed = False  # the `_ROOM` deadline runs: a later refusal must not push it out
        #: When each task's closed-lane end last launched (`_ENDED`).
        self._ended: dict[str, float] = self._kept_ends()
        self._adopt(dict(waits))
        #: The digest of the facts each task was last derived on: a task whose facts still digest to it needs no
        #: derivation.
        self._derived: dict[str, str] = {}
        #: Whether the derivation running now called a board hook, or could not settle (a transient write failure, a
        #: hold it could not read), which keeps its digest out of `_derived`.
        self._hooked = False
        self._unsettled = False
        #: The board hooks of moves already written, each task's run in the order written on notifier threads of their
        #: own: a hook runs a command for seconds, and run under `_lock` it held back the move of every task behind it.
        #: `_lanes` holds each task's notices, queued-at first and the running one included, until each returns; `_notices` the tasks waiting for one.
        self._lanes: dict[str, deque[tuple[float, Callable[[], None]]]] = {}
        self._noticing_ended = False
        self._noticing = threading.Lock()
        #: The newest harness event of each task's session, the record the session facts read, and the evidence each
        #: session fact was last carried out on, so one event is carried out once.
        self._sessions: dict[str, SessionEvent] = {}
        self._session_sent: dict[tuple[str, str], Any] = {}
        #: Why the latest dispatch of a task was not written, which the start that asked for it is refused with.
        self._unpinned: dict[str, str] = {}
        self._booted: dict[str, float] = {}
        self._lost_answered: dict[str, int] = {}
        self._unread_settles: set[str] = set()
        self._settle_answered: dict[str, tuple[int, float]] = {}
        #: The start each task needed and could not have, until its row parks the task.
        self._start_failures: dict[str, StartFailure] = {}
        #: Tasks whose dependencies are done but wait for a pin bump, and the store revision last read for them.
        self._pin_held: set[str] = set()
        #: The move last tried for each task, until the task changes lane: the same facts are not tried twice.
        self._tried: dict[str, tuple] = {}
        #: The fault each task last had written or refused, by (lane, reason): a fault is not written again on another trigger.
        self._faults: dict[str, tuple[str, str]] = {}
        self._unready_logged: dict[str, str] = {}
        #: The record each task's release was last refused on by the board, so a repaired record is tried again.
        self._lint_held: dict[str, tuple[Any, ...]] = {}
        #: The note of each task's standing Review refusal, until a change repairs it: the holder's resume carries it.
        self._refused: dict[str, str] = {}
        #: The tasks with a refused move none has landed since, which `_derived` keeps none of: the next touch derives them.
        self._refused_moves: set[str] = set()
        #: Open tasks still to watch and derive on the watches a policy write left.
        self._rewatch: set[str] = set()
        #: The Board exit each task's rules refused, not sent again by this process; the next start sends it.
        self._exit_refused: dict[str, list[Any]] = {}
        #: Tasks released into the working lane and not yet out of it again, each with the token of its latest release.
        self._released_visit: dict[str, object] = {}
        #: When each Waiting task was first heard released, for the park-release histogram.
        self._heard_at: dict[str, float] = {}
        #: How many merge webhooks wait for the lock or hold it; a pass over many tasks takes none while one does.
        self._merging = 0
        self._events = threading.Condition(threading.Lock())
        #: Set after each turn of the actor loop, for the writer of its metrics and views.
        self.turned = threading.Event()
        self._pull_revision = 0  # reads made off the lock, which move a count with no row delta or store save
        #: Set once the start has sent the phase exits and resumes owed; facts and changes are handled from then on.
        self.ready = threading.Event()

    def start(self, stop: StopEvent) -> threading.Thread:
        """Follow the feed, and the moments a policy binds to, on daemon threads until `stop` is set."""
        self._halted = stop
        stop.listen(self._cancel_timers)
        thread = threading.Thread(target=self._run, args=(stop,), name="task-actor", daemon=True)
        thread.start()
        if self._policy is not None and self._log is not None:
            from starpulse.event_log import moments  # the server imports no database stack until a store opens

            moments.follow(self.policy_moment, self._log, stop)  # a moment raised from here on touches the actor
        if self._timed_lanes or self._idle is not None or self._end is not None or isinstance(self._watches, Watches):
            self._deadlines.start(stop, thread_name="task-actor-deadlines")
        if self._end is not None:
            for _ in range(_ENDERS):
                self._enders.append(threading.Thread(target=self._run_ends, name="task-actor-ends", daemon=True))
                self._enders[-1].start()
        return thread
