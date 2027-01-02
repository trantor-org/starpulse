"""The task actor: the owner's rules pick a task's lane from its facts.

At most one rule of a lane holds (`actor/model/lane_moves.py`). The actor keeps a `PR -> tasks` and a
`task -> dependents` index, so one change touches only the tasks naming it, and when a task's pull request state, its
own lane or a dependency's changes it re-derives that task and writes the move that rule makes through the board's task
editor as `starpulse/task-actor`. The board's rules for entering Review and the machine's guards are read first
(`Board.judge`): a move one does not pass is not attempted, and the holder of a ready pull request is told what is
missing once per missing item and head, or with no live holder the task goes to Needs attention with it. A move the
board refuses anyway is a fault: the task goes to Needs attention and no other lane is tried.

An effect of a move (release or tell the holder, request a start, pin a dispatch, close a milestone) is named by the
move (`actor/model/effects.py`); the one write runs the names it is given and knows no lane.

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
waits on `unblocked` comments once, as `Flagged in Waiting: <reason>`, when a dependency nothing will finish (the board
holds no such task). A dependency Done or Archived is met.

This module wires the actor. Each concern is a module in the folder of its job, such as `starting` or `waiting`, holding its
methods and the state only it reads; what two concerns read is in `shared` or set up here.
"""

import threading
import time
from collections import Counter, deque
from collections.abc import Callable, Mapping, Sequence
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Literal

from starpulse.actor.adapters.inbound.ending.endings import EndingsMixin
from starpulse.actor.adapters.inbound.holding.holder_idle import HolderIdleMixin
from starpulse.actor.adapters.inbound.holding.session_rows import SessionRowsMixin
from starpulse.actor.adapters.inbound.measuring.actor_metrics import ActorMetrics
from starpulse.actor.adapters.inbound.measuring.metrics import MetricsMixin
from starpulse.actor.adapters.inbound.moving.derive import DeriveMixin
from starpulse.actor.adapters.inbound.moving.effects import EffectsMixin
from starpulse.actor.adapters.inbound.moving.facts import ActorFacts
from starpulse.actor.adapters.inbound.moving.notices import NoticesMixin
from starpulse.actor.adapters.inbound.moving.phases import PhasesMixin
from starpulse.actor.adapters.inbound.moving.write import WriteMixin
from starpulse.actor.adapters.inbound.reading.pull_reader import PullReader
from starpulse.actor.adapters.inbound.reading.pull_reads import PullReadsMixin
from starpulse.actor.adapters.inbound.reading.queries import QueriesMixin
from starpulse.actor.adapters.inbound.remembering.index import Index, Watching
from starpulse.actor.adapters.inbound.remembering.memos import MemosMixin
from starpulse.actor.adapters.inbound.remembering.records import RecordsMixin
from starpulse.actor.adapters.inbound.running.faults import FaultsMixin
from starpulse.actor.adapters.inbound.running.startup import StartupMixin
from starpulse.actor.adapters.inbound.running.threads import Hooks, Pressure, Retries
from starpulse.actor.adapters.inbound.running.timed_lock import TimedLock
from starpulse.actor.adapters.inbound.shared import ACTOR, BOARD, read_in_pass
from starpulse.actor.adapters.inbound.starting.dispatch import DispatchMixin
from starpulse.actor.adapters.inbound.starting.owner import OwnerStartMixin
from starpulse.actor.adapters.inbound.starting.restart import RestartMixin
from starpulse.actor.adapters.inbound.starting.start import StartMixin
from starpulse.actor.adapters.inbound.waiting.criteria import CriteriaMixin
from starpulse.actor.adapters.inbound.waiting.deadlines import DeadlinesMixin
from starpulse.actor.adapters.inbound.waiting.incident import IncidentMixin
from starpulse.actor.adapters.inbound.waiting.milestone_links import MilestoneLinksMixin
from starpulse.actor.adapters.inbound.waiting.unblock import PinGate
from starpulse.actor.adapters.inbound.waiting.until_event import UntilEventMixin
from starpulse.actor.adapters.outbound.task_memory import TaskMemory
from starpulse.actor.model.derivation import StartFailure
from starpulse.actor.model.lane_moves import moves_of
from starpulse.actor.model.limits import DEFAULT_LIMITS, SessionLimits
from starpulse.actor.ports.board_reads import LaneRequestReads
from starpulse.board.model.bindings import Hold, Watches
from starpulse.board.model.board_feed import BoardFeed
from starpulse.board.model.writes import Written
from starpulse.contracts.sessions.account_pick import Kept, OutWarning, Unopened
from starpulse.event_log.sessions import switched
from starpulse.event_log.state.bucket import Bucket
from starpulse.event_log.wakes.deadlines import Deadlines
from starpulse.event_log.wakes.wake import StopEvent
from starpulse.pulls.model.pins import LiveBuild, Pins, Repo
from starpulse.pulls.ports.forge import ForgeReads, ForgeState
from starpulse.pulls.ports.stored_pulls import FollowedPulls

if TYPE_CHECKING:  # annotation only
    from starpulse.actor.application.commands.policy_actions import DueRules, PolicyActions
    from starpulse.event_log.log.event_log import EventLog
    from starpulse.sessions.capacity import Capacity
    from starpulse.sessions.ports.harness import SessionRestarts

__all__ = ["ACTOR", "TaskActor", "guards_of", "moves_of"]
#: The `idle` the actor answers itself: it confirms, nudges and resumes a holder in process, and wakes a released task.
IN_PROCESS = "in-process"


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
    CriteriaMixin,
    MilestoneLinksMixin,
    PhasesMixin,
    PullReadsMixin,
    DeriveMixin,
    MemosMixin,
    DeadlinesMixin,
    SessionRowsMixin,
    EndingsMixin,
    RestartMixin,
    HolderIdleMixin,
    StartMixin,
    OwnerStartMixin,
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
    `main_green` is the SHA of main's latest commit that passed its required checks (None: none passed, or no source),
    and `owner_source` the `source` prefix of the tasks that pass closes while nothing waits on them (empty: none).
    `alert_prefix` is the label prefix of the alert owner tasks whose sessions the actor starts itself (None: none).
    """

    def __init__(
        self,
        feed: BoardFeed,
        store: FollowedPulls,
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
        answer_link: Callable[..., tuple[str, str, dict[str, Any]]] | None = None,
        answer_start: Callable[[Mapping[str, Any]], tuple[str, str, dict[str, Any]]] | None = None,
        answer_switch: Callable[..., tuple[str, str, dict[str, Any]]] | None = None,
        answered: Callable[[str, dict[str, Any]], None] = lambda _event_id, _fields: None,
        alive: Callable[[str], bool] = lambda _task: False,
        live: LiveBuild | None = None,
        advance: Callable[[str, str, str], bool | None] | None = None,
        read: Callable[[str], Mapping[str, Any] | None] = lambda _task: None,
        memories: Callable[[], Mapping[str, Mapping[str, Any]]] | None = None,
        idle: Callable[[str, str], bool | None] | Literal["in-process"] | None = None,
        resume: Callable[..., object] | None = None,
        session_gone: Callable[[str], bool] = lambda _session: False,
        kept_waiting: Callable[[str, str], Kept | None] = lambda _task, _verb: None,
        out_warning: Callable[[str, Unopened], OutWarning | None] = lambda _task, _start: None,
        ran_out: Callable[[str, str], tuple[str, float] | None] = lambda _task, _session: None,
        background_at: Callable[[str], float | None] = lambda _task: None,
        helpers_running: Callable[[str], bool] = lambda _session: False,
        sequences: Mapping[str, Sequence[str]] = MappingProxyType({}),
        awaits: Sequence[str] = (),
        log: EventLog | None = None,
        state: Bucket | None = None,
        requests: LaneRequestReads | None = None,
        capacity: Capacity | None = None,
        launch: Callable[[str], object] | None = None,
        session_start: Callable[..., None] | None = None,
        ask_start: Callable[..., object] | None = None,
        restarts: SessionRestarts | None = None,
        main_green: Callable[[], str | None] | None = None,
        owner_source: str = "",
        started: Callable[[str], bool] = lambda _task: False,
        mergeable: Callable[[str, int], str | None] = lambda _repo, _number: None,
        head: Callable[[str, int], str | None] | None = None,
        forge: ForgeReads | None = None,
        forge_state: ForgeState | None = None,
        conflicts: Callable[[dict[str, Any], str, str], None] = lambda _record, _answer, _tip: None,
        checks: Callable[[dict[str, Any]], None] | None = None,
        publish: Callable[[str, bytes], None] | None = None,
        create: Callable[[str, str, str], str | None] | None = None,
        remember: Callable[[Mapping[str, Mapping[str, Any]]], Mapping[str, Written]] | None = None,
        policy: PolicyActions | None = None,
        due_rules: DueRules | None = None,
        deployed: str = "",
        guards: Mapping[tuple[str, str], Mapping[str, Any]] = MappingProxyType({}),
        alert_prefix: str | None = None,
        limits: SessionLimits = DEFAULT_LIMITS,
        replaceable: Callable[[str], bool] = lambda session: True,
        takes_typed: Callable[[str], bool] = lambda session: True,
        merge_label: str | None = None,
        bus_board: str = "default",
    ) -> None:
        #: The label whose task a bot's merge still approves the render of (`[board.actor] merge_label`); None: none.
        self._merge_label = merge_label
        #: The times and counts a session is held to (`[session]`).
        self._limits = limits
        #: Whether a session holding a task can be watched; one that cannot is never replaced.
        self._replaceable = replaceable
        #: Whether a session takes a line while it runs; one that does not is reopened with it as its prompt.
        self._takes_typed = takes_typed
        #: Carries out the actions of the policy bindings a moment matches; None carries out none.
        self._policy = policy
        #: What decides each restart the actor makes on its own; with none, it makes none.
        self._due_rules = due_rules or policy
        self._read = read_in_pass(read, lambda: self._memory.landed)
        self._idle = self._holder_wake if idle == IN_PROCESS else idle
        #: Whether a session's process no longer runs, given its id; a name that is no session is never gone.
        self._session_gone = session_gone
        #: Every task's memory in one read, each one kept and not yet written in place of its record's.
        self._memories = (lambda: self._memory.over(memories)) if memories else None
        #: The writes of a pass held under the lock land once it lets go (`TimedLock`'s `released`).
        self._memory = TaskMemory(
            self._read,
            lambda name, memory: self._edit_or_owe(name, {"actorMemory": memory}, ""),
            remember,
            deferring=lambda: self._lock.owned(),
        )
        #: Each non-Board machine's links that exit on a skill machine's state, when there is somewhere to send the exit.
        self._links = _exit_links(feed.machines) if advance else {}
        if advance and (phases := feed.phase_machine) in feed.machines:  # pull requests end phases that link no machine
            self._links.setdefault(str(phases), [])
        self._feed = feed
        self._init_until_event(pins, board_repo, repos, latest, latest_sha, bus_board)
        self._init_phases(advance, sequences)
        self._open = Index(store.rev)
        self._init_pull_reads(store, awaits, owner_source)
        self._init_derive(started, deployed)
        self._init_holder_idle(resume, background_at, helpers_running, log, requests)
        self._init_start(alive)
        self._init_owner(alert_prefix)
        self._init_dispatch(answer_link, answer_start, answer_switch, answered)
        self._init_incident(cite, publish, create)
        self._init_write(edit, judge, guards)
        self._store = store
        #: The board's watches, which a policy write replaces; the actor derives on the copy `_adopt` took of them.
        self._watches = waits
        self._holds: tuple[Hold, ...] = getattr(waits, "holds", ())
        #: The lane that waits on a pull request's end, whatever the board names it.
        self._review = feed.roles.review
        self._moves = moves
        self._clock = clock
        #: Epoch seconds, which a task's `entered` and `expect_by` are in; `clock` is monotonic and has no date.
        self._wall = wall
        #: When each timed task's deadline falls, if still ahead; a fired one derives its task again.
        self._deadlines = Deadlines(self._derive_overdue, clock=wall)
        self._halted = StopEvent()
        #: The live reads of a pull request's facts, and the bound of each await on one: a head's checks, a base push's
        #: mergeability. The actor asks it, and gets a value or nothing.
        #: The actor's series: refusals, latencies, derivations, touches, reads and the gauges `publish` sets.
        self.metrics = ActorMetrics()
        self.reads = PullReader(
            store,
            checks=checks,
            mergeable=mergeable,
            live_head=head,
            forge=forge,
            state=forge_state,
            main_green=main_green,
            clock=lambda: self._clock(),  # a test swaps the actor's clock
            wall=lambda: self._wall(),
            hand_in=self._hand_in,
            arm=self._deadlines.arm,
            cancel=self._deadlines.cancel,
            later=self._read_later,
            derive_main=self._derive_main_readers,
            read_failed=lambda read: self.metrics.read_errors.labels(read).inc(),
            await_missed=lambda wait: self.metrics.await_misses.labels(wait).inc(),
            heard=conflicts,
        )
        #: The in-process wakes of a release and a send-back; any other `idle` wakes no one.
        self._released = self._wake_released if idle == IN_PROCESS else _ignore
        self._returned = self._wake_nudge if idle == IN_PROCESS else _ignore
        self._watching = Watching()
        self._gate = PinGate(feed, store, repos, pin_rule, pins, live)
        self._port = ActorFacts(self)
        self._lock = TimedLock(
            clock,
            self.metrics.lock_hold,
            self.metrics.lock_blocked,
            self._memory.flush,
            passes=lambda: self._pressure.merging_here(),
        )
        self._log = log
        self._forge_state = forge_state
        #: The `state` bucket the starts, stops and incident requests other contexts hand the actor are kept in.
        self._state = state
        self._capacity, self._launch, self._session_start = capacity, launch, session_start
        self._ask_start = ask_start  # the start `POST /api/v1/tasks/{id}:start` handed over: the actor launches it
        self._session_restarts = restarts  # stops and resumes the session of a restart a request asked for
        self._room_armed = False  # the `_ROOM` deadline runs: a later refusal must not push it out
        #: The account a board that pauses a task out of usage keeps its `verb` start waiting for, None when it does not.
        self._kept_waiting = kept_waiting
        #: What a paused board says of a start of new work kept on a harness out of usage, None for any other.
        self._out_warning = out_warning
        #: The session of a task, narrowed to the one named, that posted usage says is to leave its account, and when
        #: that account has usage again; None while it may stay.
        self._ran_out = ran_out
        self._paused_tasks: set[str] = set()  # those whose card names that account, each judged again as room changes
        self._adopt({lane: dict(facts) for lane, facts in waits.items()})
        #: The digest of the facts each task was last derived on: a task whose facts still digest to it needs no
        #: derivation.
        self._derived: dict[str, str] = {}
        #: The board hooks of moves already written, each task's run in the order written on notifier threads of their
        #: own: a hook runs a command for seconds, and run under `_lock` it held back the move of every task behind it.
        #: Set after each turn of the actor loop, for the writer of its metrics and views.
        self.turned = threading.Event()
        self._hooks = Hooks(lambda: self._wall(), self.turned)
        self._retries = Retries()
        self._pressure = Pressure()
        #: The start each task needed and could not have, until its row parks the task: the park waits on a board that may be locked.
        self._start_failures: dict[str, StartFailure] = {}
        #: The phase deadline each task's park was last tried at; the next start tries it again.
        self._phase_fired: dict[str, float] = {}
        #: The settle each task heard while the board could not read it, which its next read replays onto its record.
        self._unread_settles: dict[str, list[Any]] = {}
        #: Open tasks still to watch and derive on the watches a policy write left.
        self._rewatch: set[str] = set()
        #: What each task's last record changes led to, by the row version each read, oldest first, and the writes
        #: (`task:changes` fields) handled before the record change of their row version.
        self._outcomes: dict[str, tuple[deque[tuple[int, str]], list[Mapping[str, Any]]]] = {}
        #: The Board exit each task's rules refused, not sent again by this process; the next start sends it.
        self._exit_refused: dict[str, list[Any]] = {}
        #: Set once the start has indexed the open tasks and read their pull requests.
        self.indexed = threading.Event()
        #: Set once the start has sent the phase exits and resumes owed; facts and changes are handled from then on.
        self.ready = threading.Event()

    @property
    def derivations(self) -> Counter[str]:
        """How many times each task's waits were derived, for the tests and a diagnosis."""
        return self.metrics.derivations

    def board_swapped(
        self,
        waits: Mapping[str, Mapping[str, str]],
        moves: Mapping[tuple[str, str], str],
        guards: Mapping[tuple[str, str], Mapping[str, Any]],
    ) -> None:
        """Derive every open task again on another version of the Board machine, whose watches, moves and guards
        replace the held ones; each is as the constructor takes it."""
        with self._pressing(), self._lock:
            self._watches, self._moves, self._guards = waits, moves, guards
            self._review = self._feed.roles.review
            self._links = _exit_links(self._feed.machines) if self._advance else {}
            # every open task, not only the watched ones: a lane the old version did not watch may be watched now
            self._rewatch.update(agent["id"] for agent in self._feed.open_tasks(()))
            self._reread_watches(moved=True)
        self.policy_written()

    def start(self, stop: StopEvent) -> threading.Thread:
        """Follow the feed, and the moments a policy binds to, on daemon threads until `stop` is set."""
        self._halted = stop
        if self._policy is not None:
            self._policy.stopping = stop
        self.close_cut_off_runs()  # before a moment or a waiting start is handed, so only a stopped run is open
        if self._state is not None:
            switched.recover(self._state)  # before a switch is heard, so only a stopped actor's marks are left
        thread = threading.Thread(target=self._run, args=(stop,), name="task-actor", daemon=True)
        thread.start()
        if self._policy is not None and self._log is not None:
            from starpulse.event_log.readers import moments  # the server imports no database stack until a store opens

            moments.follow(self.policy_moment, self._log, stop)  # a moment raised from here on touches the actor
        self._rearm_windows()
        timed = self._timed_lanes or self._policy is not None or self._idle is not None
        if timed or isinstance(self._watches, Watches):
            self._deadlines.start(stop, thread_name="task-actor-deadlines")
        return thread
