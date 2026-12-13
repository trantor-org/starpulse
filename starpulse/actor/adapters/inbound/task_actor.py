"""The task actor: a task advances itself on the facts its lane waits on.

A machine state's `waits` name a fact kind and the event that leaves the state when the fact holds
(`machine_definition.WAIT_FACTS`). The actor keeps a `PR -> tasks` and a `task -> dependents` index, so one change
touches only the tasks naming it, and when a task's pull request state, its own lane or a dependency's changes it
re-derives that task's waits and writes the first that holds through the board's task editor as `starpulse/task-actor`.
The actor reads the board's rules and the machine's guards as facts first (`Board.judge`) and skips a move one does not
hold; the board writer accepts every move it makes. A move so refused is logged and counted, and not tried again until the
task's facts change or the actor next starts: the board reads its rules and guards at start, and one that stopped
refusing changes no fact of the task, so the checkpoint keeps no task with a refused move, and a refused phase exit is
not marked sent. A move to Done the board refuses (a Definition of Done item
left open) is commented on the task as `Held from Done: <reason>`; the last item checked tries the move again. A release to Ready the board refuses (a
declared guard or any other refusal) leaves the task in its lane with the refusal as a comment and no
operator question, because no operator move clears a task record alone, and the release is tried again when the task's
description, profile, labels or dependencies change. A start
re-derives every open task once, which is the recovery for a change that happened while the server was down.

A lifecycle machine whose phase state links a skill machine with `exits` (`submachines[].exits`) advances that phase
too: when the skill machine reaches an exit state the actor calls `advance(machine, task, event)` with the exit's event,
once per visit to the phase, and only for the skill machine the task's current phase links. A link that lists `routes`
(phase state to event) sends instead the event for the phase that follows it in the `sequences` entry of the task's
kind, else its type (`decide` for a decide task, `default` for a type it does not name), when one is listed; the exit's own event serves every other sequence.
The Board's phase is a task's lane, and its links count only when the actor writes every event they exit on; a skill placement from before the task entered
the lane is the last visit's and advances nothing.

A Waiting task parked on event subjects (the `kind: event` entries of its Start Criteria) is released by the first
event of any of them: the actor keeps a `subject -> tasks` index, `event_seen(subject)` is the follower's call for each
machine event the bridge names, and a task parking on a subject asks `latest(subject, since)` whether its last event happened since the
park, so an event racing the park releases at once; a wait met before the park releases only for a subject whose entry says `accept_met: true`. No evaluator is polled.

Nothing derives a lane on a period. A task moves when a fact its lane watches changes: its own record, a dependency's
lane or checked criteria, a pull request, an event it waits on, or its deadline. Each derivation of a task in a lane that
waits on `deps_done` comments once, as `Flagged in Waiting: <reason>`, when a dependency nothing will finish (the board
holds no such task). A dependency Done or Archived is met. The start derivation reads every open
task not unchanged since the actor's checkpoint once as recovery and logs each move it makes as a defect: a move the
events should have made before it. The checkpoint (`CHECKPOINT`) keeps the digest of the facts each task was
last derived on, saved while the actor runs and again on a clean stop; a start derives only the tasks whose digest
differs, and every open task when no checkpoint is readable or the lanes' waits and moves changed since it.
"""

import hashlib
import json
import logging
import math
import queue
import re
import threading
import time
from collections import Counter, defaultdict, deque
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import datetime
from functools import partial
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Literal
from zoneinfo import ZoneInfo

from starpulse.actor.adapters.inbound.task_facts import ActorFacts
from starpulse.actor.model import TaskTouched, Trigger, derivation, incident_park
from starpulse.actor.model.derivation import (
    ATTENTION_QUESTION,
    DEFAULT_ASK,
    DEFAULT_OPTIONS,
    DELIVERS_LINK_ASK,
    DONE_HELD,
    FACTS,
    FAULT,
    FAULT_NEXT,
    SPENT_NUDGE,
    TERMINAL,
    epoch,
)
from starpulse.board.adapters.holder_idle import DISPATCHED, HARNESS_MACHINE, HolderUnreachable
from starpulse.board.adapters.lane_requests import LaneRequests
from starpulse.board.model import criteria
from starpulse.board.model.acceptance import open_criteria, resolved
from starpulse.board.model.bindings import Watches
from starpulse.board.model.board_feed import BoardFeed
from starpulse.board.model.claims import freezer_session, unfreeze_refusal
from starpulse.board.model.feed.views import LEAN_READS
from starpulse.board.model.markdown import (
    attention_reason,
)
from starpulse.board.model.rollup import checks_verdict
from starpulse.board.model.seam import (
    COMMENT_CAP,
    FLAGGED,
    HELD,
    OPERATOR,
    LaneRequest,
    TaskEditor,
    TaskReader,
    TaskRememberer,
    Written,
    moved_by,
    settling,
)
from starpulse.contracts.signals import QUIETED, trails
from starpulse.event_log import events as machine_events
from starpulse.event_log import incident_requests, link_events, start_intents, start_requests, usage_limits
from starpulse.event_log.deadlines import Deadlines
from starpulse.event_log.incident_scope import INCIDENT_LABEL, Reach, chosen, dependency_closure, holds, token
from starpulse.event_log.incident_scope import finders as finders_of
from starpulse.event_log.kept_text import kept
from starpulse.event_log.wake import StopEvent, save_on_change
from starpulse.harness_telemetry.model.harness import WOKE
from starpulse.machine_engine.model.phase import phase_machine
from starpulse.pulls.adapters.inbound.pull_deliveries import apply_merge
from starpulse.pulls.adapters.inbound.pull_reader import AWAITS, JUDGED, PullReader
from starpulse.pulls.adapters.inbound.task_memory import TaskMemory, digest
from starpulse.pulls.adapters.inbound.unblock import PinGate
from starpulse.pulls.adapters.outbound.pull_requests import PULL_URL, pull_record
from starpulse.pulls.model import actor_faults
from starpulse.pulls.model.histogram import Histogram
from starpulse.pulls.model.pins import LiveBuild, Pins, Repo

if TYPE_CHECKING:  # annotation only: the pull store and the event log open the database stack
    from starpulse.event_log.event_log import Entry, EventLog
    from starpulse.pulls.adapters.inbound.policy_actions import PolicyActions
    from starpulse.pulls.adapters.outbound.pulls import PullStore
    from starpulse.sessions.capacity import Capacity
lazy from starpulse.contracts import operator_ask
lazy from starpulse.sessions.capacity import HEADROOM
lazy from starpulse.sessions.identity import same_session

logger = logging.getLogger(__name__)

__all__ = ["ACTOR", "ATTENTION_QUESTION", "LINT_REFUSED", "SPENT_NUDGE", "TaskActor", "moves_of"]

#: The actor every write of the task actor names.
ACTOR = "starpulse/task-actor"
#: The machine whose phase is a task's lane.
BOARD = "board"
MILESTONE = "milestone"
#: What the task actor comments when the board refuses a task's release to Ready, before the refusal.
LINT_REFUSED = "Release to Ready refused, repair the record to release it:"


REFUSALS_METRIC = "starpulse_task_actor_refusals_total"
#: The reason of a refusal no guard rule made: a hook, a store error or a raised exception.
OTHER_REFUSAL = "other"
PIN_HELD_METRIC = "starpulse_task_actor_pin_held"
RECOVERY_FINISHED_METRIC = "starpulse_task_actor_recovery_finished"
MERGED_WAITING_METRIC = "starpulse_task_actor_merged_review_waiting"
DERIVE_METRIC = "starpulse_task_actor_derive_seconds"
TOUCH_METRIC = "starpulse_task_actor_touches_total"
IDLE_HOLDERS_METRIC = "starpulse_task_actor_idle_holders"
IDLE_SINCE_METRIC = "starpulse_task_actor_idle_holder_since_timestamp_seconds"
READY_METRIC = "starpulse_task_actor_ready_tasks"
HOOK_SINCE_METRIC = "starpulse_task_actor_hook_since_timestamp_seconds"
HOLDER_RESUME = "HOLDER_RESUME"
#: The `idle` the actor answers itself: it confirms, nudges and resumes a holder in process, and wakes a released task.
IN_PROCESS = "in-process"
_REFUSAL_CHARS = 300


def _refusal_step(refusal: str) -> str:
    return f"{refusal[:_REFUSAL_CHARS]}; fix it and push"


_CRITERION_CHARS = 200
#: The deliver states after its pull request opened.
_DELIVERED = frozenset({"pr_opened", "ci_green", "pr_ready"})
#: Nudges or resumes a fault with no progress between gets before the next one moves the task to Needs attention: an
#: idle holder gets one nudge, whatever it has left, and a lost one one resume.
_ONE_TRY = 1
#: The `resumed` flag of a resume sent in Review: it spends Review's try alone, so a send-back is resumed even after a
#: refused one.
_OPERATOR_RESUME = "operator"
RESTART_CHECKPOINT = (
    "Restart checkpoint "  # the comment a client posts before it stops a holder to resume the same session
)
#: Blocks of one prompt's Stop hook in a row (a settle the turn resumed from, no prompt between) that park the task.
_BLOCKED_STOPS = 5
#: Seconds between two progress lines of the start recovery.
_PROGRESS_S = 30.0
#: Seconds a dispatched or resumed session has to report its start; a healthy dispatch reports within seconds.
_START_BOUND_S = 300.0
#: The prefix of the deadline key that checks a resume's start, apart from a task's own overdue deadline.
_STARTED = "started:"
#: The prefix of the deadline key that checks the session a restart resumes started.
_RESTARTED = "restarted:"
#: The prefix of the deadline key that runs again a resume the board or the session-start service did not answer.
_RETRY = "retry:"
#: The prefix of the deadline key that runs again a closed-lane end whose reap failed (hc unreachable).
_REAP = "reap:"
#: Seconds before each rerun of a failed end: bounded, so a down hc gets a few reaps rather than a launch every minute.
END_RETRY_S = (60.0, 300.0, 900.0, 1800.0)
#: The worker state keeping when each task's closed-lane end last launched, so a worker start's catch-up skips a settle
#: that end already answered.
_ENDED = "task-actor.ended"
_SESSION_STARTED = "SESSION_STARTED"  # a session began or took a prompt: the harness event a resume waits for
_SETTLED = "SESSION_SETTLED"
_STOPPED = "SESSION_STOPPED"
_PROMPTED = frozenset({_SESSION_STARTED, "SESSION_DISPATCHED", "SESSION_ENDED"})  # each begins or closes a turn
_AT_WORK = WOKE - {DISPATCHED}  # the events a session itself reports while it works: a dispatch is only sent to one
#: Seconds the exposition waits for the actor lock before it leaves out the series that need it.
_LOCK_WAIT_S = 2.0
#: The touch causes that name a source; any other cause names a task or a subject, so its trigger is the source.
_TOUCH_SOURCES = frozenset(
    {
        "record",
        "holds read",
        "deadline",
        "phase_resumed",
        "pull requests projected",
        "pull request store saved",
        "merge webhook",
        "main checks run",
        "session settled",
    }
)
READ_ERRORS_METRIC = "starpulse_task_actor_read_errors_total"
AWAIT_MISSES_METRIC = "starpulse_task_actor_await_misses_total"
LATENCY_METRIC = "starpulse_task_actor_latency_seconds"
#: The upper bounds of the latency histogram's buckets, in seconds; the count past the last is the `+Inf` bucket's.
BUCKETS_S = (0.001, 0.0025, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0, 60.0)
PROJECTION_METRIC = "starpulse_task_actor_projection_seconds"
HANDOFF_METRIC = "starpulse_task_actor_handoff_seconds"
MERGE_MOVE_METRIC = "starpulse_task_merge_move_seconds"
PARK_RELEASE_METRIC = "starpulse_task_park_release_seconds"
RECEIPT_DONE_METRIC = "starpulse_task_receipt_done_seconds"
MERGE_RECEIPT_LOCK_METRIC = "starpulse_task_actor_merge_receipt_lock_seconds"
MERGE_LOCK_WAIT_METRIC = "starpulse_task_actor_merge_lock_wait_seconds"
MERGE_BOARD_WRITE_METRIC = "starpulse_task_actor_merge_board_write_seconds"
#: The facts whose write moves a task because its pull requests ended; the merge-to-move histogram observes them.
_MERGE_FACTS = frozenset({"pr_terminal", "pr_merged", "pr_merged_unfinished"})
#: Most seconds start recovery waits for the saves and changes pending before it takes its next task, so steady traffic
#: slows recovery down but never stops it.
_YIELD_S = 2.0
#: Most seconds start recovery waits for a merge webhook that waits for the lock, a hang guard: a merge is rare and moves
#: its task for an operator, so unlike steady traffic it is never outwaited.
_MERGE_YIELD_S = 30.0
#: The worker state holding the digest of the facts each task was last derived on, and of the waits and moves it was
#: derived under, so a start derives only the tasks that changed since.
CHECKPOINT = "pulls:task-actor"
#: Bumped when a fact function reads something new or reads it differently, or a checkpoint comes to mean something
#: else: a checkpoint of another revision is unread.
_FACTS_REVISION = 9
#: The longest a delivery run lasts: its gates and push are bounded at three hours, and marking the PR ready follows.
RUN_MAX_S = 4 * 3600.0
#: Seconds between two saves of the checkpoint while the actor runs.
#: Seconds after a task's derived facts change before the checkpoint is saved.
_CHECKPOINT_DEBOUNCE_S = 10.0
_NOTICE_JOIN_S = 10.0
#: Most notifier threads running board hooks at once: a released hook waits up to a minute on a session start, so a
#: start recovery releasing many tasks serves this many of them at a time.
_NOTIFIERS = 8
#: Most closed-lane ends running at once: each waits for its session to exit, and a reap is a process tree inside the
#: caps its hook runs under.
_ENDERS = 4
#: The bounds of the projection and handoff histograms: a pin walk takes seconds, and the 10 s bound is the measure.
SLOW_BUCKETS_S = (0.1, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0, 60.0, 120.0, 300.0, 600.0)
#: The bounds of the park-release histogram: a release takes seconds, and a late one hours.
PARK_RELEASE_BUCKETS_S = (1.0, 10.0, 60.0, 300.0, 900.0, 3600.0, 14400.0, 43200.0)
#: Seconds to wait before each retry of a write that found the board database locked.
LOCK_BACKOFF_S = (0.1, 0.4, 1.6)

#: The facts whose event parks a task in Needs attention: the comment is also its stored ask, a question.
_ASKS = (
    "overdue",
    "pr_failing",
    "pr_closed_unmerged",
    "ask_requested",
    "pr_merged_unfinished",
)

#: The facts a comment or a description write alone raises, which the view does not show.
_COMMENTED = frozenset(
    (
        "answer_recorded",
        "operator_pushback",
        "pr_closed_unmerged_complete",
        "wait_requested",
        "ask_requested",
        "archive_requested",
        "landed_requested",
        "move_requested",
        "freeze_requested",
        "unfreeze_requested",
    )
)
#: The only facts a frozen task's lane waits on: the requests to freeze or lift the freeze.
_FREEZES = ("freeze_requested", "unfreeze_requested")
#: The waits whose one event leads to In Progress for a task a session was dispatched to, else to Ready.
_RESUMES = frozenset({"deps_done", "criteria_met"})
#: The facts whose move into In Progress releases nothing: the operator's own word, the task's session resuming a phase,
#: or a not-green pull request.
_OWN_ENTRIES = frozenset({"operator_pushback", "move_requested", "phase_resumed"})
_LAUNCH = "launch"  # the operator moved an unheld task in: the actor starts its session
_POLICY = "policy"  # a policy's `start_session` asked for a session: the actor starts it
_PICK = "pick"  # the scheduler picked a task: the actor starts its session
_LIMIT = "limit"  # a session stopped on its Claude account's usage limit: the actor moves it or waits for room
_KEPT = (_LAUNCH, _POLICY, _PICK, _LIMIT)  # the starts that wait in the log until sent
_ROOM = "room:"  # the deadline that tries again the starts refused for CPU or memory
#: The clock a freeze's `at` and a stalled park's nudge time are written on, the operator's.
_FREEZE_ZONE = ZoneInfo("America/Phoenix")


def _clock_label(epoch: float) -> str:
    return datetime.fromtimestamp(epoch).astimezone().strftime("%a %H:%M %Z")


def _later(delay: float, fn: Callable[..., None], *args: Any) -> threading.Timer:
    timer = threading.Timer(delay, fn, args=args)
    timer.daemon = True
    timer.start()
    return timer


def _ignore(*_args: str) -> None:
    return None


def _run_ended(delivery: Mapping[str, Any]) -> bool:
    # a run links its pull request as it opens it: a link still missing after its `DELIVER_FINISHED` was refused or went unconfirmed
    trail = delivery.get("trail") or ()
    return bool(trail) and trail[-1]["event"] == "DELIVER_FINISHED"


def _run_left(delivery: Mapping[str, Any], now: float) -> float:
    """Seconds a queued delivery run may still be running, 0 when none is: it says so from `DELIVER_STARTED` to
    `DELIVER_FINISHED`, through every gate before its pull request opens, and no run lasts past `RUN_MAX_S`, so a
    finish that was never published holds nothing for good."""
    marks = ("DELIVER_STARTED", "DELIVER_FINISHED")
    last = next((step for step in reversed(delivery.get("trail") or ()) if step["event"] in marks), None)
    return max(0.0, last["at"] + RUN_MAX_S - now) if last and last["event"] == "DELIVER_STARTED" else 0.0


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


_LINTED = ("description", "model", "effort", "title", "type", "milestone", "impact", "urgency", "tier", "source")


def _lint_record(agent: Mapping[str, Any]) -> tuple[Any, ...]:
    """The parts of a task's record the board's release refusals read, which a repair changes and a comment does not."""
    return (
        *(agent.get(field) for field in _LINTED),
        tuple(agent["labels"]),
        tuple(agent.get("dependencies", ())),
        tuple(agent.get("references", ())),
    )


# The sessions an incident's record names as working its fault; an older record names its first finder only.
def _view(
    agent: Mapping[str, Any],
) -> tuple[
    str,
    tuple[str, ...],
    tuple[str, ...],
    tuple[bool, ...],
    str,
    tuple[tuple[str, str], ...],
    tuple[str, ...],
    tuple[str, ...],
]:
    """The parts of a task's record the actor re-derives on: its lane, dependencies, pull requests, checked criteria,
    a digest of its final summary, its freeze, the pull requests it delivers and its references (the Review guard reads them; a link the task already holds leaves its pull requests unchanged). A Done task the feed publishes as a dot (`done_dot`) holds neither dependencies nor pull requests."""
    ticks = tuple(criterion["checked"] for criterion in agent.get("criteria", ()))
    return (
        agent["state"],
        tuple(agent.get("dependencies", ())),
        tuple(agent.get("prs", ())),
        ticks,
        hashlib.sha1((agent.get("final_summary") or "").strip().encode(), usedforsecurity=False).hexdigest()[:8],
        tuple(sorted((agent.get("frozen") or {}).items())),
        tuple(agent.get("delivered", ())),
        tuple(agent.get("references", ())),
    )


def _rules_digest(
    waits: Mapping[str, Mapping[str, str]], moves: Mapping[tuple[str, str], str], sequences: Mapping[str, Sequence[str]]
) -> str:
    """A digest of the lanes' waits, the moves and the phase sequences, which a checkpoint is valid under."""
    drawn = [_FACTS_REVISION, waits, {f"{lane}|{event}": target for (lane, event), target in moves.items()}, sequences]
    return hashlib.sha1(json.dumps(drawn, sort_keys=True, default=dict).encode(), usedforsecurity=False).hexdigest()[
        :16
    ]


def moves_of(machine: Mapping[str, Any]) -> dict[tuple[str, str], str]:
    """`{(lane, event): target lane}` for the transitions of a drawn machine (`snapshot.describe`), and the same moves
    under `(lane, "<event>:<target>")`, which tells an event that leads to several lanes which one a request names."""
    moves = {(move["source"], move["event"]): move["target"] for move in machine["transitions"]}
    return moves | {
        (move["source"], f"{move['event']}:{move['target']}"): move["target"] for move in machine["transitions"]
    }


#: How many of a hold's reasons its comment lists; the rest are counted.
HOLD_REASONS_LISTED = 3


def _hold_comment(prefix: str, reasons: Sequence[str]) -> str:
    """The comment for a hold: the first few `reasons` and a count of the rest, clipped to the comment cap."""
    text = f"{prefix} {'; '.join(reasons[:HOLD_REASONS_LISTED])}"
    if len(reasons) > HOLD_REASONS_LISTED:
        text += f" (and {len(reasons) - HOLD_REASONS_LISTED} more)"
    return f"{text}."[:COMMENT_CAP]


def _unstarted_why(session: str) -> str:
    return f"a dispatch of session {session} reported no start within {_START_BOUND_S:.0f} s"


class TaskActor:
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
        edit: TaskEditor,
        waits: Mapping[str, Mapping[str, str]],
        moves: Mapping[tuple[str, str], str],
        judge: TaskEditor,
        repos: Sequence[Repo] = (),
        pin_rule: str | None = None,
        pins: Pins | None = None,
        board_repo: str | None = None,
        clock: Callable[[], float] = time.monotonic,
        wall: Callable[[], float] = time.time,
        latest: Callable[[str, float], bool] | None = None,
        latest_sha: Callable[[str], str | None] | None = None,
        link: Callable[[str, str], None] = lambda _task, _url: None,
        cite: Callable[[str, str, Sequence[str]], None] = lambda _task, _uuid, _refs: None,
        answer_link: Callable[[Mapping[str, Any]], tuple[str, str, dict[str, Any]]] | None = None,
        answer_start: Callable[[Mapping[str, Any]], tuple[str, str, dict[str, Any]]] | None = None,
        answered: Callable[[str, dict[str, Any]], None] = lambda _event_id, _fields: None,
        alive: Callable[[str], bool] = lambda _task: False,
        live: LiveBuild | None = None,
        advance: Callable[[str, str, str], None] | None = None,
        read: TaskReader = lambda _task: None,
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
        checks: Callable[[dict[str, Any]], None] | None = None,
        publish: Callable[[str, bytes], None] | None = None,
        incidents: Mapping[str, Reach] = MappingProxyType({}),
        create: Callable[[str, str], str | None] | None = None,
        remember: TaskRememberer | None = None,
        policy: PolicyActions | None = None,
        deployed: str = "",
    ) -> None:
        #: The event subject of the next StarPulse deploy, which a task whose session start failed on a board fault waits
        #: on in Waiting; empty parks that task in Needs attention.
        self._deployed = deployed
        #: Carries out the actions of the policy bindings a moment matches; None carries out none.
        self._policy = policy
        #: Files the owner task of an incident from its title and source and answers its id; None files none.
        self._create = create
        #: The owner this actor filed for each incident source, until the feed reports it: a second open in that gap joins it.
        self._made: dict[str, str] = {}
        #: Sends an incident's subject and body to NATS (`[bridge]` on); None publishes none.
        self._publish = publish
        #: Each incident type's default scope (`[bridge.incidents.<type>]`).
        self._incidents = incidents
        #: GitHub's pull request now, read once before an idle settle parks a task on one the store still holds open.
        self._live_pull = live_pull
        #: The tries of each task's write the board refused as locked, whose next try waits off the lock.
        self._lock_tries: dict[str, int] = {}
        #: The resume or restart each task's `retry:` deadline runs again (`_resume`).
        self._retrying: dict[str, Callable[[], None]] = {}
        #: The session whose dispatch to a task is mid-write, so its retry runs only while that session still holds it.
        self._dispatching: dict[str, str] = {}
        #: Whether a session was ever dispatched to a task, given its id, which the start event answers.
        self._started = started
        #: Stores the `holds` link of a session to a task, or with None removes it: the assignee renders that link.
        self._hold = hold
        self._owner_source = owner_source
        self._read = read
        #: Starts, or reuses, the session a task resumes on; the actor's own resume and release wake call it.
        self._resumer = resume
        self._idle = self._holder_wake if idle == IN_PROCESS else idle
        #: Ends a task's holder session once idle (`[bridge] end`), and the lanes where a task's session is ended.
        self._end = end
        self._end_lanes = end_lanes
        #: Whether a session's process no longer runs, given its id; a name that is no session is never gone.
        self._session_gone = session_gone
        #: Whether the session holding a task still runs a command it moved to the background, given the task's id.
        self._background = background
        #: The end lane each task's session was last ended for on its entry, by the lane event or the board's read of
        #: the move, whichever came first: the other is the same entry.
        self._entered_end: dict[str, str] = {}
        #: The closed-lane tasks with a session stop's end waiting to run: the burst of stops of one busy turn queues one.
        self._stop_ends: set[str] = set()
        #: The failed ends each closed-lane task's `reap:` deadline has run again, cleared by an end that succeeds.
        self._end_retries: dict[str, int] = {}
        #: Per task, how often it left its closed lane: an end queued before one is skipped when it runs.
        self._end_cancelled: Counter[str] = Counter()
        #: The ends waiting for a thread that runs them: an end waits for its reap for seconds to minutes, so it never
        #: holds a hook thread, and a burst of ends queues here rather than in processes. One task's ends run in turn.
        self._ends: queue.SimpleQueue[Callable[[], None] | None] = queue.SimpleQueue()
        self._enders: list[threading.Thread] = []
        self._end_turns: defaultdict[str, threading.Lock] = defaultdict(threading.Lock)
        self._memories = memories
        self._memory = TaskMemory(
            read, lambda name, memory: self._edit_retrying(name, {"actorMemory": memory}, ""), remember
        )
        self._advance = advance
        #: The phases a task of each type goes through, in order (`[sequences]`); `default` serves an unnamed type.
        self._sequences = sequences
        #: The machines whose unfinished placement of a task holds its settled session (`awaits`).
        self._awaiting = tuple(awaits)
        self._unfinished = unfinished
        #: The parent's declared `(name, path)` submodules: with them and `board_repo`, a task citing pull requests has its
        #: unfinished work answered here, never by `unfinished`.
        self._submodules = submodules
        #: Each non-Board machine's links that exit on a skill machine's state, when there is somewhere to send the exit.
        self._links = _exit_links(feed.machines) if advance else {}
        self._feed = feed
        self._store = store
        self._edit = edit
        self._judge = judge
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
        self._admitted: set[str] = set()  # released tasks the room guard admitted, whose move `_release` follows
        #: When each holder's newest stop or settle happened: an older tool or skill event does not wake it.
        self._quiet: dict[str, float] = {}
        #: Each holder's settles since its last prompt, session start or end: more than one means a Stop hook resumed the turn.
        self._settles: dict[str, int] = {}
        #: Each holder's prompts, session starts and ends so far: a queued blocked-Stop check parks only its own turn.
        self._turns: dict[str, int] = {}
        #: The tasks whose holder settled while the board could not read the task, which no memory can be kept on: the
        #: next derivation that reads one settles it again, as its holder may never settle again. An archived task is
        #: never one: no derivation reads it, and each move of its kept session would end that session again.
        self._unread_settles: set[str] = set()
        #: When each timed task's deadline falls, if still ahead; a fired one derives its task again.
        self._deadlines = Deadlines(self._derive_overdue, clock=wall)
        #: The one-shot timers a retry armed (`_later`), which `stop` cancels: none outlives the actor to run on a closed store.
        self._timers: set[threading.Timer] = set()
        self._timers_lock = threading.Lock()
        self._halted: StopEvent | None = None
        #: The live reads of a pull request's facts, and the bound of each await on one: a head's checks, a base push's
        #: mergeability. The actor asks it, and gets a value or nothing.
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
        )
        self._dates: dict[str, tuple[str, ...]] = {}
        self._latest = latest
        self._latest_sha = latest_sha
        self._commits: dict[str, dict[str, str]] = {}  # a task -> the commit each subject it waits on must contain
        self._accepts: dict[
            str, frozenset[str]
        ] = {}  # a task -> the subjects whose park accepts an event recorded before it
        #: The in-process wakes of a release and a send-back; any other `idle` wakes no one.
        self._released = self._wake_released if idle == IN_PROCESS else _ignore
        self._returned = self._wake_nudge if idle == IN_PROCESS else _ignore
        self._link = link
        #: Stores each ref a task lacks as a `cites` link of it, given the task's name and UUID.
        self._cite = cite
        self._answer_link = answer_link
        self._answer_start = answer_start
        self._answered = answered
        self._branches_read: set[str] = set()
        #: The tasks the board does not hold that an unlinked pull request's branch names: its pull requests are read
        #: again only once that task's record changes, as a task created after its pull request does.
        self._branches_unheld: set[str] = set()
        #: The pull requests linked by the incident owner their title names, so an unlinked one is not linked again.
        self._titles_linked: set[str] = set()
        self._alive = alive
        #: The event subjects each gated task waits on, and for each subject the tasks waiting on it.
        self._gates: dict[str, tuple[str, ...]] = {}
        self._until: dict[str, set[str]] = {}
        #: The subjects of each gated task's gate that an event, or a last event at its park, has announced.
        self._heard: dict[str, set[str]] = {}
        #: Whether the start derivation is running, which only recovers moves the events missed.
        self._recovering = False
        self._gate = PinGate(feed, store, repos, pin_rule, pins, live)
        self._pins = pins
        self._board_repo = (
            board_repo  # the repository whose pull requests read as a bare `PR #N`; another repo links its URL
        )
        self._port = ActorFacts(self)
        self._lock = threading.RLock()
        #: Each open task's lane, dependencies and pull requests as the actor last saw them.
        self._seen: dict[str, tuple[str, tuple[str, ...], tuple[str, ...], tuple[bool, ...]]] = {}
        self._catching_up: set[str] = set()  # tasks whose lane change `_derive` is handling, so it runs once
        self._by_pr: dict[str, set[str]] = {}
        #: What each pull request last read as, so a refresh that changed nothing derives nothing.
        self._pull_states: dict[str, tuple[str, str | None, bool, str, str, str, str, int]] = {}
        self._log = log
        #: The request each task asks the actor to carry out, read from its History.
        self._requests = requests or (LaneRequests(log.engine) if log is not None else None)
        self._capacity, self._launch, self._session_start = capacity, launch, session_start
        self._blocked: set[str] = set()  # the tasks whose last start Sessions refused
        self._room_armed = False  # the `_ROOM` deadline runs: a later refusal must not push it out
        #: When each task's closed-lane end last launched (`_ENDED`).
        self._ended: dict[str, float] = kept(log, _ENDED, dict)() if log is not None else {}
        self._adopt(dict(waits))
        #: The digest of the facts each task was last derived on, read back from the checkpoint; a task whose facts
        #: still digest to it needs no derivation at start.
        self._derived: dict[str, str] = self._restored_checkpoint()
        self._kept: dict[str, str] = dict(self._derived)
        #: Set when `_derived` changes, so the checkpoint saver writes it after a debounce.
        self._derived_moved = threading.Event()
        #: Whether the derivation running now called a board hook, or could not settle (a transient write failure, a
        #: hold it could not read), which keeps its digest out of the checkpoint.
        self._hooked = False
        self._unsettled = False
        #: The task whose session settle is deriving it: its answered ask closes a checked task with no pull request left.
        self._settling = ""
        #: The board hooks of moves already written, each task's run in the order written on notifier threads of their
        #: own: a hook runs a command for seconds, and run under `_lock` it held back the move of every task behind it.
        #: `_lanes` holds each task's notices, queued-at first and the running one included, until each returns; `_notices` the tasks waiting for one.
        self._lanes: dict[str, deque[tuple[float, Callable[[], None]]]] = {}
        self._notices: queue.SimpleQueue[str | None] = queue.SimpleQueue()
        self._noticing_ended = False
        self._noticing = threading.Lock()
        self._notifiers: list[threading.Thread] = []
        #: How long each derivation ran, by the lane the task was in and whether a board hook ran in it.
        self._derive_seconds: dict[tuple[str, bool], Histogram] = {}
        #: How often each source touched a task, by the lane it was in: a cause named in `_TOUCH_SOURCES`, else its trigger.
        self._touches: Counter[tuple[str, str]] = Counter()
        #: Tasks whose dependencies are done but wait for a pin bump, and the store revision last read for them.
        self._pin_held: set[str] = set()
        self._store_rev = store.rev
        #: The move last tried for each task, until the task changes lane: the same facts are not tried twice.
        self._tried: dict[str, tuple] = {}
        #: The fault each task last had written or refused, by (lane, reason): a fault is not written again on another trigger.
        self._faults: dict[str, tuple[str, str]] = {}
        self._unready_logged: dict[str, str] = {}
        #: The record each task's release was last refused on by the board, so a repaired record is tried again.
        self._lint_held: dict[str, tuple[Any, ...]] = {}
        #: The note of each task's standing Review refusal, until a change repairs it: the holder's resume carries it.
        self._refused: dict[str, str] = {}
        #: The tasks with a refused move none has landed since, which the checkpoint keeps none of: a start derives them.
        self._refused_moves: set[str] = set()
        #: Open tasks still to watch and derive on the watches a policy write left.
        self._rewatch: set[str] = set()
        #: The Board exit each task's rules refused, not sent again by this process; the next start sends it.
        self._exit_refused: dict[str, list[Any]] = {}
        self._released_visit: set[str] = set()  # tasks released into the working lane and not yet out of it again
        self._metrics = threading.Lock()
        #: The writes the board refused, by the key of the rule that refused them (`OTHER_REFUSAL` for none).
        self._refusals: Counter[str] = Counter()
        #: How many writes landed within each bound of `BUCKETS_S`, then how many in all, and their seconds summed.
        self._buckets = [0] * (len(BUCKETS_S) + 1)
        self._sum = 0.0
        #: How long each projection of the pull request store ran, and how long a store save waited for the actor.
        self._projection = Histogram(SLOW_BUCKETS_S)
        self._handoff = Histogram(SLOW_BUCKETS_S)
        #: Seconds from a pull request's merge to the write that moved the task citing it.
        self._merge_move = Histogram(SLOW_BUCKETS_S)
        self._receipt_done = Histogram(BUCKETS_S)
        #: Seconds from the first event a Waiting task was released on to the write that moved it, and when each was heard.
        self._park_release = Histogram(PARK_RELEASE_BUCKETS_S)
        self._heard_at: dict[str, float] = {}
        #: The webhook receipt each task's move was last timed from: a task reopened onto the same merge is not timed again.
        self._receipt_timed: dict[str, float] = {}
        #: Seconds a merge webhook waited for the lock, and the board write of each move a merge made.
        self._merge_receipt_lock = Histogram(BUCKETS_S)
        self._merge_lock_wait = Histogram(BUCKETS_S)
        self._merge_board_write = Histogram(BUCKETS_S)
        #: How many merge webhooks wait for the lock or hold it; start recovery takes no task while one does.
        self._merging = 0
        #: How many store saves, task or move changes and projections wait for the lock or hold it; start recovery takes
        #: its next task only when none does. `_events` is notified each time one ends.
        self._pending = 0
        self._events = threading.Condition(threading.Lock())
        #: Set by a store save; `_saved_at` is the clock when the oldest unread save happened.
        self._saved = threading.Event()
        self._saved_at = 0.0
        #: Set after each turn of the actor loop, for the writer of its metrics and views.
        self.turned = threading.Event()
        #: The last scrape's merged Review and idle holder counts, what they were read at, and until when they hold.
        self._counted: tuple[tuple[int, int, int], float, int, tuple[int, float, int]] | None = None
        self._pull_revision = 0  # reads made off the lock, which move a count with no row delta or store save
        #: Set once the start's derivation of every open task is done. A task or move change and a store
        #: save are handled from `indexed` on, while it runs.
        self.ready = threading.Event()
        #: Set once the start sweep has indexed the open tasks and read their pull requests, before it derives them.
        self.indexed = threading.Event()
        #: How many times each task's waits were derived, for the tests and a diagnosis.
        self.derivations: Counter[str] = Counter()

    def exposition(self) -> str:
        """Prometheus text of the writes the board refused, how long a fact took to become a landed write, and whether the
        actor is alive: whether start recovery finished and the merged Review tasks not yet Done."""
        with self._metrics:
            counts, total = list(self._buckets), self._sum
            refusals = sorted(self._refusals.items()) or [(OTHER_REFUSAL, 0)]
            timed = sorted(self._derive_seconds.items())
            touches = sorted(self._touches.items())
        held = self._held_counts()
        errors, misses = self.reads.counts()
        derives = [
            line
            for (lane, hook), histogram in timed
            for line in histogram.samples(DERIVE_METRIC, f'lane="{lane}",hook="{str(hook).lower()}"')
        ]
        samples = [
            f'{LATENCY_METRIC}_bucket{{le="{bound:g}"}} {count}'
            for bound, count in zip(BUCKETS_S, counts, strict=False)
        ]
        return "\n".join(
            [
                f"# HELP {REFUSALS_METRIC} Writes the board refused to the task actor.",
                f"# TYPE {REFUSALS_METRIC} counter",
                *(f'{REFUSALS_METRIC}{{reason="{reason}"}} {count}' for reason, count in refusals),
                f"# HELP {LATENCY_METRIC} Seconds from the task actor observing a fact to its write landing.",
                f"# TYPE {LATENCY_METRIC} histogram",
                *samples,
                f'{LATENCY_METRIC}_bucket{{le="+Inf"}} {counts[-1]}',
                f"{LATENCY_METRIC}_sum {total:g}",
                f"{LATENCY_METRIC}_count {counts[-1]}",
                *self._projection.lines(
                    PROJECTION_METRIC, "Seconds each projection of the pull request store ran, the pin walk included."
                ),
                *self._handoff.lines(
                    HANDOFF_METRIC, "Seconds from a pull request store save to the task actor reading it."
                ),
                *self._merge_move.lines(
                    MERGE_MOVE_METRIC, "Seconds from a pull request's merge to the write that moved its task."
                ),
                *self._park_release.lines(
                    PARK_RELEASE_METRIC, "Seconds from an event a parked task waited on to the write that released it."
                ),
                *self._receipt_done.lines(
                    RECEIPT_DONE_METRIC, "Seconds from receiving a merge webhook to the write that moved its task."
                ),
                *self._merge_receipt_lock.lines(
                    MERGE_RECEIPT_LOCK_METRIC,
                    "Seconds from receiving a merge webhook to holding the task actor's lock: the inbox save, the claim, the write and the lock wait.",
                ),
                *self._merge_lock_wait.lines(
                    MERGE_LOCK_WAIT_METRIC, "Seconds a merge webhook waited for the task actor's lock."
                ),
                *self._merge_board_write.lines(
                    MERGE_BOARD_WRITE_METRIC, "Seconds the board write that moved a merged pull request's task took."
                ),
                f"# HELP {DERIVE_METRIC} Seconds each derivation of a task's waits ran, by lane and whether a board hook ran.",
                f"# TYPE {DERIVE_METRIC} histogram",
                *derives,
                f"# HELP {TOUCH_METRIC} Times a source touched a task to derive it, by the lane the task was in.",
                f"# TYPE {TOUCH_METRIC} counter",
                *(f'{TOUCH_METRIC}{{lane="{lane}",source="{source}"}} {count}' for (lane, source), count in touches),
                f"# HELP {READ_ERRORS_METRIC} Reads of a pull request's facts or of main's health that failed, by read.",
                f"# TYPE {READ_ERRORS_METRIC} counter",
                *(f'{READ_ERRORS_METRIC}{{read="{read}"}} {count}' for read, count in errors),
                f"# HELP {AWAIT_MISSES_METRIC} Awaits whose bound fell with no end event, by await: a defect of the source.",
                f"# TYPE {AWAIT_MISSES_METRIC} counter",
                *(f'{AWAIT_MISSES_METRIC}{{await="{wait}"}} {count}' for wait, count in misses),
                f"# HELP {RECOVERY_FINISHED_METRIC} 1 once the start recovery derived every open task, else 0.",
                f"# TYPE {RECOVERY_FINISHED_METRIC} gauge",
                f"{RECOVERY_FINISHED_METRIC} {int(self.ready.is_set())}",
                *self._held_lines(held),
                *self._hook_since_lines(),
                *(self._policy.metric_lines() if self._policy is not None else []),
                "",
            ]
        )

    def _held_counts(self) -> tuple[int, int, tuple[int, float, int]] | None:
        """The series that read the actor's state under its lock (the tasks held for a pin) and the merged Review tasks,
        read after it is released. None when another thread holds the lock past `_LOCK_WAIT_S`: a scrape must answer
        then, since a held lock is what the recovery gauge reports."""
        if not self._lock.acquire(timeout=_LOCK_WAIT_S):
            return None
        try:
            pin_held = len(self._pin_held)
        finally:
            self._lock.release()
        return pin_held, *self._counts()  # the feed reads hold no lock

    def _counts(self) -> tuple[int, tuple[int, float, int]]:
        """The merged Review and idle holder counts, read again only after a task or machine row delta, a pull request
        save or read, or the end of a delivery run a count waited on."""
        revision = (
            self._feed.row_revision,
            self._store.rev,
            self._pull_revision,
        )  # before the reads: a delta during them reads again
        if self._counted is None or self._counted[0] != revision or self._wall() >= self._counted[1]:
            tasks = self._feed.open_tasks()
            waiting = sum(map(self._merged_review, tasks))
            idle, until = self._idle_holders(tasks)
            self._counted = (revision, until, waiting, idle)
        return self._counted[2], self._counted[3]

    def _idle_holders(self, tasks: Sequence[dict[str, Any]]) -> tuple[tuple[int, float, int], float]:
        """The In Progress tasks whose session reads settled with no event awaited (a settle the actor left to a resume
        that did not wake it, an attended task's excepted: its operator drives that session), when the oldest became so
        (0 when none; a time, not an age, since the text is rewritten only after a turn), and the Ready tasks waiting.
        With them, when the first delivery run one waits on can no longer be running, which no event says."""
        since, ready, until = [], 0, math.inf
        for agent in tasks:
            if agent["state"] == self._feed.roles.ready:
                ready += 1
            elif agent["state"] == self._feed.roles.working and agent.get("mode") != "attended":
                placed = self._feed.machine_task(HARNESS_MACHINE, agent["id"])
                if placed and placed["state"] != "active":
                    if not (awaited := self._awaits(agent)):
                        since.append(placed["active"])
                    elif (
                        awaited["event"] == "deliver machine"
                        and (opening := self._feed.delivery_phase)
                        and (delivery := self._feed.machine_task(opening, agent["id"]))
                    ):
                        now = self._wall()
                        if left := _run_left(delivery, now):
                            until = min(until, now + left)
        return (len(since), min(since, default=0.0), ready), until

    def _merged_untried(self, agent: dict[str, Any]) -> bool:
        """Whether a Review task has a merged proof pull request and the actor has tried no move for it."""
        return agent["id"] not in self._tried and self._merged_review(agent)

    def _merge_after_entry(self, agent: dict[str, Any], merged: float | None) -> bool:
        # a merge before a parked task's entry waited on the operator, and one before a reopen is no new delivery
        roles = self._feed.roles
        floors = {
            roles.working: derivation.work_floor(self._port, agent),
            roles.attention: derivation.entered(agent),
        }
        return merged is not None and merged >= floors.get(agent["state"], 0.0)

    def _merged_review(self, agent: dict[str, Any]) -> bool:
        """Whether a Review task has a merged proof pull request, whatever move was tried or refused."""
        if agent["state"] != self._review or agent.get("frozen"):
            return False  # a frozen task keeps its lane: its merge is no wait the actor owes a move
        records = [self._record(url) for url in derivation.proof_prs(self._port, agent)]
        return any(record and record["state"] == "MERGED" for record in records)

    @staticmethod
    def _held_lines(held: tuple[int, int, tuple[int, float, int]] | None) -> list[str]:
        if held is None:
            return []
        pin_held, waiting, (idle, idle_since, ready) = held
        return [
            f"# HELP {PIN_HELD_METRIC} Waiting tasks whose dependencies are done but wait for a pin bump to merge.",
            f"# TYPE {PIN_HELD_METRIC} gauge",
            f"{PIN_HELD_METRIC} {pin_held}",
            f"# HELP {MERGED_WAITING_METRIC} Review tasks with a merged pull request that have not reached Done, including one whose move was refused.",
            f"# TYPE {MERGED_WAITING_METRIC} gauge",
            f"{MERGED_WAITING_METRIC} {waiting}",
            f"# HELP {IDLE_HOLDERS_METRIC} In Progress tasks whose session is settled with no CI check or awaited machine to wait on.",
            f"# TYPE {IDLE_HOLDERS_METRIC} gauge",
            f"{IDLE_HOLDERS_METRIC} {idle}",
            f"# HELP {IDLE_SINCE_METRIC} Epoch seconds the longest-settled such session became so; 0 when none.",
            f"# TYPE {IDLE_SINCE_METRIC} gauge",
            f"{IDLE_SINCE_METRIC} {int(idle_since)}",
            f"# HELP {READY_METRIC} Tasks in the Ready lane.",
            f"# TYPE {READY_METRIC} gauge",
            f"{READY_METRIC} {ready}",
        ]

    def _retry_after(self, delay: float, fn: Callable[..., None], *args: Any) -> None:
        """Run `fn(*args)` once in `delay` seconds (`_later`), unless this actor's `stop` is set first: it cancels the
        timers armed, so none outlives the actor to run on a closed store."""
        with self._timers_lock:
            if self._halted is not None and self._halted.is_set():
                return
            self._timers = {timer for timer in self._timers if not timer.finished.is_set()}
            if timer := _later(delay, fn, *args):
                self._timers.add(timer)

    def _cancel_timers(self) -> None:
        with self._timers_lock:
            for timer in self._timers:
                timer.cancel()
            self._timers.clear()

    def start(self, stop: StopEvent) -> threading.Thread:
        """Follow the feed, and the moments a policy binds to, on daemon threads until `stop` is set."""
        self._halted = stop
        stop.listen(self._cancel_timers)
        thread = threading.Thread(target=self._run, args=(stop,), name="task-actor", daemon=True)
        thread.start()
        threading.Thread(target=self._follow_store, args=(stop,), name="task-actor-store", daemon=True).start()
        if self._log is not None:
            threading.Thread(
                target=self._keep_checkpoint, args=(stop,), name="task-actor-checkpoint", daemon=True
            ).start()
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

    def store_changed(self) -> None:
        """Tell the actor the pull request store saved. Only a flag is set, as the saving thread must not wait."""
        if not self._saved.is_set():
            self._saved_at = self._clock()
        self._saved.set()

    def timed_projection(self, project: Callable[[], None]) -> Callable[[], None]:
        """`project` that records how long each run took, however it ends."""

        def timed() -> None:
            started = self._clock()
            try:
                project()
            finally:
                self._projection.observe(self._clock() - started)

        return timed

    def _follow_store(self, stop: StopEvent) -> None:
        """Re-derive the tasks whose pull requests changed as soon as the store saves, ahead of the projection that
        saved it finishing its pin walk."""
        self.indexed.wait()
        stop.listen(self._saved.set)  # a stop wakes the wait below, which then sees it
        try:
            while not stop.is_set():
                self._saved.wait()
                if stop.is_set():
                    return
                try:
                    with self._pressing():
                        self._saved.clear()
                        self._store_saved(self._saved_at)
                except Exception:  # one pass must not end the thread
                    logger.exception("task actor: cannot read the pull request store")
        finally:
            stop.unlisten(self._saved.set)

    @contextmanager
    def _pressing(self) -> Iterator[None]:
        """Count the body as waiting for the lock or holding it, so start recovery yields to it."""
        with self._events:
            self._pending += 1
        try:
            yield
        finally:
            with self._events:
                self._pending -= 1
                self._events.notify_all()

    def _yield(self) -> None:
        """Wait, up to `_YIELD_S`, until no save, change or projection is pending, then until no merge webhook is."""
        with self._events:
            self._events.wait_for(lambda: not (self._pending or self._saved.is_set()), timeout=_YIELD_S)
            self._events.wait_for(lambda: not self._merging, timeout=_MERGE_YIELD_S)

    def _store_saved(self, saved: float) -> None:
        with self._lock:
            observed = self._clock()
            self._handoff.observe(observed - saved)
            self.touch(self._webhooks(self._read_pulls(), "pull request store saved"), observed)

    def _stuck(self, agent: dict[str, Any]) -> tuple[str, ...]:
        """The dependencies that will not finish on their own: the Board holds no such task."""
        missing = self._missing(agent)
        return tuple(
            f"{dependency} is not on the board" for dependency in agent["dependencies"] if dependency in missing
        )

    def _missing(self, agent: dict[str, Any]) -> tuple[str, ...]:
        return derivation.missing(self._port, agent)

    def _cleared(self, dependency: str) -> bool:
        return derivation.cleared(self._port, dependency)

    def _derive_overdue(self, name: str) -> None:
        """Derive a task again at its own deadline, so a Waiting task goes overdue with no event to wake it."""
        if name.startswith(AWAITS):
            self.reads.lapsed(name)
            return
        if name.startswith(_STARTED):
            self._resume_unstarted(name.removeprefix(_STARTED))
            return
        if name.startswith(_RESTARTED):
            self._restart_unstarted(name.removeprefix(_RESTARTED))
            return
        if name.startswith(_RETRY):
            task = name.removeprefix(_RETRY)
            with self._lock:
                again = self._retrying.pop(task, None)
            if again is not None:
                self._queue(task, again)
            return
        if name == _ROOM:
            self._room_armed = False
            self.capacity_changed()
            return
        if name.startswith(_REAP):
            with self._lock:
                self._end_closed(name.removeprefix(_REAP))
            return
        with self._lock:
            self.touch([TaskTouched(name, Trigger.ON_ALERT, "deadline")])

    def _resume_unstarted(self, name: str) -> None:
        """The bound on a dispatch's start fell: a harness trail still ending on the dispatch means its session never
        started, so the board restarts it once (`_restarted`) and moves the task to Needs attention naming the dispatch
        only when the restart's own start never came either."""
        with self._lock:
            agent = self._feed.task(name, lean=True)
            placed = self._feed.machine_task(HARNESS_MACHINE, name)
            last = ((placed or {}).get("trail") or [{}])[-1]
            if agent is None or agent["state"] != self._feed.roles.working or last.get("event") != DISPATCHED:
                return
            session = (last.get("data") or {}).get("session", "")
            if self._idle is None or self._restarted(name, agent, f"{_unstarted_why(session)}; "):
                self._attend(
                    name,
                    _unstarted_why(session),
                    "dispatch never started",
                    "Start one by hand or rescope?",
                    ("start a session on it by hand", "rescope the task"),
                    unstarted=True,
                )
                return
        self._send_restart(name)

    def _run(self, stop: StopEvent) -> None:
        self._feed.wait_replayed()
        changes = self._feed.follow_changes()
        with self._lock:
            observed = self._clock()
            tasks = self._feed.open_tasks()
            memories = self._memories() if self._memories else {}
            with self._memory.batched():  # the first boot keeps every task's memory in one write, not one per task
                for agent in tasks:
                    self._index(agent, memories.get(agent["id"]))
            self._read_pulls()
            if (
                self._idle is not None
            ):  # a settle while down is replayed by `follow_holder_idle`; `confirm` spares a busy holder
                with self._memory.batched():
                    for agent in tasks:
                        if agent["state"] == self._feed.roles.working and (awaited := self._awaits(agent)):
                            self._memory.keep(agent["id"], awaited=awaited)
                for agent in tasks:
                    if agent["state"] != self._feed.roles.working:
                        continue
                    if self._mid_turn(agent["id"]):  # before any settle runs: `_awake` is empty until the tail is read
                        self._awake.add(agent["id"])
                    if self._mid_turn(agent["id"], _AT_WORK, frozenset({_STOPPED, DISPATCHED})):
                        self._at_work.add(agent["id"])
                    self._settle_busy_hold(agent["id"])  # a busy hold, which only an event ends, settles again
            open_ids = {agent["id"] for agent in tasks}
            self._derived = {name: digest for name, digest in self._derived.items() if name in open_ids}
            self._derived_moved.set()
        self.indexed.set()
        recovery = threading.Thread(
            target=self._recovered, args=(tasks, observed, stop), name="task-actor-recovery", daemon=True
        )
        recovery.start()  # a task or move change, a phase exit above all, is handled while recovery derives the rest

        def stopped() -> None:
            changes.put(("stop", {}))  # a stop wakes the wait below, which then sees it

        stop.listen(stopped)
        try:
            while not stop.is_set():
                self.turned.set()
                kind, data = changes.get()
                if kind in ("task", "move"):
                    handle = self._changed if kind == "task" else self._moved
                    try:
                        with self._pressing():
                            handle(data)
                    except Exception as error:  # one change must not end the actor
                        self._unhandled(kind, data["id"], error)
        finally:
            stop.unlisten(stopped)
            recovery.join(timeout=_NOTICE_JOIN_S)  # a move recovery makes after the notices close would miss its hook
            self._end_notices()

    def _unhandled(self, kind: str, name: str, error: Exception) -> None:
        # a change the actor could not handle is a fault on its task naming the event, never repaired later
        logger.exception("task actor: cannot handle the %s change of %s", kind, name)
        try:
            with self._lock:
                agent = self._feed.task(name, lean=True)
                if agent is not None:
                    self._fault(agent, f"handle the {kind} change of {name}", error)
        except Exception:  # the fault itself must not end the actor
            logger.exception("task actor: cannot report the %s change of %s", kind, name)

    def _recovered(self, tasks: Sequence[dict[str, Any]], observed: float, stop: StopEvent) -> None:
        self._recover(tasks, observed, stop)
        self.ready.set()

    def _recover(self, tasks: Sequence[dict[str, Any]], observed: float, stop: StopEvent | None = None) -> None:
        """Move each Review task whose pull request merged, then send each phase's missed exit, then derive every other
        open task whose facts differ from the checkpoint's (all of them when none is readable). A merge or a verdict that
        landed while the actor was down is the move an operator waits on, so neither waits for the derive of the whole
        board, which takes minutes. Each task is handled under its own hold of the lock, so a store save or a task
        change is handled between two tasks instead of waiting for the pass to end."""
        started = self._clock()
        report = self._reporter(started)
        names = sorted(agent["id"] for agent in tasks)
        with self._lock:
            merged = [
                agent["id"] for agent in sorted(tasks, key=lambda agent: agent["id"]) if self._merged_untried(agent)
            ]

        def derive(batch: Sequence[str], offset: int) -> int:
            moved = 0
            known = self._batched()
            for done, name in enumerate(batch, offset + 1):
                if stop is not None and stop.is_set():
                    break  # a stopped actor closes its notices: a move made after would miss its hook
                self._yield()
                with (
                    self._lock,
                    self._feed.pinned_rows(),
                ):  # the flag holds only under the lock, so no other thread's move reads it
                    if stop is not None and stop.is_set():
                        break  # the stop came while this pass waited for the lock
                    if not self._unchanged(name, known):
                        self._recovering = True
                        try:
                            self._derive(name, observed)
                        finally:
                            self._recovering = False
                        moved += 1
                report("derived", done, len(names))
            return moved

        derived = derive(merged, 0)
        self._exit_all(tasks, lambda done, total: report("exited the phases of", done, total), stop)
        settled = set(merged)
        derived += derive([name for name in names if name not in settled], len(merged))
        self.checkpoint()
        self._resume_dropped([agent["id"] for agent in tasks if agent["state"] == self._feed.roles.working])
        logger.info(
            "task actor: start recovery finished: %d tasks in %.1fs, %d unchanged since the checkpoint",
            derived,
            self._clock() - started,
            len(names) - derived,
        )

    def _resume_dropped(self, names: Sequence[str]) -> None:
        """Resume each In Progress task a stop left owed its release hook or its session's revival, and bound again the
        start of a restart whose bound the stop lost."""
        memories = self._memories() if self._memories else None  # one read, not one per open task
        for name in names:
            kept = self._memory.of(name) if memories is None else memories.get(name) or {}
            if "restarting" in kept:
                self._deadlines.arm(_RESTARTED + name, self._wall() + _START_BOUND_S)
            if {"release_due", "revive"} & kept.keys() and not self._session_live(name):
                self._queue(name, lambda name=name: self.holder_ended(name))

    def _ported(self, known: Mapping[str, dict[str, Any]] | None) -> ActorFacts:
        return self._port if known is None else ActorFacts(self, known)

    def _batched(self) -> dict[str, dict[str, Any]]:
        """Every open task and each task one depends on, in two reads, for the digests of a pass of recovery. A pass
        that starts on these reads a task changed since only to digest it differently, which derives it once more."""
        known = {agent["id"]: agent for agent in self._feed.open_tasks(LEAN_READS)}
        wanted = {name for agent in known.values() for name in agent["dependencies"]} - known.keys()
        return known | self._feed.tasks_of(wanted)

    def _reporter(self, started: float) -> Callable[[str, int, int], None]:
        """A function that logs how far recovery has come, at most once every `_PROGRESS_S`."""
        last = started

        def report(stage: str, done: int, total: int) -> None:
            nonlocal last
            now = self._clock()
            if now - last >= _PROGRESS_S:
                last = now
                logger.info("task actor: start recovery %s %d of %d after %.0fs", stage, done, total, now - started)

        return report

    def _exit_all(
        self,
        tasks: Sequence[Mapping[str, Any]],
        report: Callable[[int, int], None] = lambda done, total: None,
        stop: StopEvent | None = None,
    ) -> None:
        """Send the exit event each of `tasks`, and each open task a phase machine places, is due, taking the lock once
        per task and stopping at the first task a stopped actor reaches. A phase machine keeps every placement it made (tens of thousands, nearly all of closed tasks), and
        `_exit_phase` reads every parent for the task it takes, so each open task is swept once and a closed task's
        placement not at all."""
        agents = {agent["id"]: agent for agent in self._feed.open_tasks({"entered_at"})}
        memories = self._memories() if self._memories else {}
        open_ids = agents.keys()
        names = {agent["id"] for agent in tasks} if BOARD in self._links else set()
        for parent in self._links.keys() - {BOARD}:
            names.update(
                name for name in self._feed.machine_task_ids(parent) if self._feed.current_id(name) in open_ids
            )
        swept = sorted(names)
        for done, name in enumerate(swept, 1):
            if stop is not None and stop.is_set():
                break  # a stopped actor closes its notices: an exit made after would miss its hook
            # a task owing none waited, live, behind the changes the lock served instead
            if self._exit_owed(name, memories.get(name), agents.get(name)):
                self._yield()
                with self._lock:
                    if stop is not None and stop.is_set():
                        break
                    self._exit_phase(name)
            report(done, len(swept))

    def _watch(self, name: str, agent: dict[str, Any]) -> bool:
        """Index the event subjects `agent` waits on in a gated lane; True when they differ from the last call's. A
        subject heard since the park counts, so an event racing the park releases at once; an earlier event counts only
        if `accept_met`. A commit wait counts any recorded build containing the commit, before or after the park."""
        gate = criteria.subjects(agent["start_criteria"]) if agent["state"] in self._gated_lanes else ()
        commits = criteria.commits(agent["start_criteria"]) if gate else {}
        accepted = criteria.accepting_met(agent["start_criteria"]) if gate else frozenset()
        if (
            gate == self._gates.get(name, ())
            and commits == self._commits.get(name, {})
            and accepted == self._accepts.get(name, frozenset())
        ):
            return False
        entered = derivation.entered(agent)
        heard = {
            subject
            for subject in gate
            if self._happened(subject, commits.get(subject), 0.0 if subject in accepted else entered)
        }
        logger.info("task actor: %s waits on %s, already heard %s", name, sorted(gate), sorted(heard))
        self._unwatch(name)
        self._gates[name] = gate
        if accepted:
            self._accepts[name] = accepted
        if commits:
            self._commits[name] = commits
        for subject in gate:
            self._until.setdefault(subject, set()).add(name)
        if heard:
            self._heard[name] = heard
        return True

    def _happened(self, subject: str, commit: str | None, since: float) -> bool:
        """Whether `subject`'s last event is recorded at or after `since`; a wait on `commit` ignores `since` and is met
        by any recorded build containing it, before or after the park."""
        if commit is not None:
            return self._latest_sha is not None and self._contains(self._latest_sha(subject), self._merge_of(commit))
        return self._latest is not None and self._latest(subject, since)

    def _unwatch(self, name: str) -> None:
        for subject in self._gates.pop(name, ()):
            self._until[subject].discard(name)
            if not self._until[subject]:
                del self._until[subject]
        self._heard.pop(name, None)
        self._heard_at.pop(name, None)
        self._commits.pop(name, None)
        self._accepts.pop(name, None)

    def event_seen(self, subject: str, sha: str | None = None) -> None:
        """Derive the Waiting tasks parked on `subject` again: the first event on a subject they wait on releases them.

        A task parked for a commit is released only by an event whose `sha` build contains that commit."""
        with self._lock:
            names = sorted(
                name
                for name in self._until.get(subject, ())
                if (commit := self._commits.get(name, {}).get(subject)) is None
                or self._contains(sha, self._merge_of(commit))
            )
            logger.info("task actor: event %s matched Waiting tasks %s", subject, names or "none")
            for name in names:
                self._heard.setdefault(name, set()).add(subject)
                self._heard_at.setdefault(name, self._wall())
            self.touch([TaskTouched(name, Trigger.ON_ALERT, subject) for name in names])

    def _merge_of(self, commit: str) -> str | None:
        """`commit`, or for a task key the merge commit of that task's latest merged pull request (by merge time), None before one. A
        settled task counts, and one with no linked pull request takes the latest merged one its branch names."""
        keys = self._feed.keys
        name = keys.canonical(commit) if keys else commit
        agent = self._feed.held(name, lean=True)
        if agent is None:
            return commit
        records = [record for url in agent["prs"] if (record := pull_record(self._store, url))]
        if not records and keys and self._board_repo:
            merged = self._store.find(repo=self._board_repo, state="MERGED", bodies=False)
            records = [record for record in merged if keys.for_branch(record.get("headRefName")) == name]
        latest = sorted(records, key=lambda record: record.get("mergedAt") or "", reverse=True)
        return next((record["mergeSha"] for record in latest if record["mergeSha"]), None)

    def _contains(self, sha: str | None, commit: str | None) -> bool:
        return bool(
            sha and commit and self._pins and self._board_repo and self._pins.reaches(self._board_repo, commit, sha)
        )

    def _index(self, agent: dict[str, Any], memory: Mapping[str, Any] | None = None) -> None:
        """Take `agent`'s lane, dependencies, pull requests and checked criteria into the indexes; `memory` is its memory
        when the caller read it with the rest, else it is read here."""
        name = agent["id"]
        for url in self._seen.get(name, ("", (), (), ()))[2]:
            self._by_pr.get(url, set()).discard(name)
        self._seen[name] = _view(agent)
        memory = self._memory.of(name) if memory is None else memory
        if "start_ask" in memory:
            self._start_asked.add(name)
        left = memory.get("lane_entered", [""])[0]
        if left != agent["state"]:
            if left:  # a task the actor first meets has no entry it saw: a restart re-reads each one
                self._end_entered(name, agent["state"])
            entered = agent.get("entered") or 0.0
            kept: dict[str, Any] = {"lane_entered": [agent["state"], entered]}
            roles = self._feed.roles
            # an answer out of Needs attention is no new delivery: work merged while parked stays shipped
            if agent["state"] == roles.working and left != roles.attention:
                kept["work_floor"] = entered
                kept["floor_summary"] = (agent.get("final_summary") or "").strip()
            elif agent["state"] not in (roles.working, roles.attention):
                kept["work_floor"] = kept["floor_summary"] = None
            self._memory.keep(name, restart=None, **kept)  # a restart wanted in one stay In Progress is not the next's
        self._watch(name, agent)
        for url in agent.get("prs", ()):
            self._by_pr.setdefault(url, set()).add(name)

    def _changed(self, data: dict[str, Any]) -> None:
        """Re-derive what a change of one task's record touches: the task itself when its lane, dependencies, pull
        requests or checked criteria changed, and the tasks depending on it when its lane or checked criteria did: a
        dependency stays open for criteria its dependent may not need."""
        observed = self._clock()
        name, agent = data["id"], data["agent"]
        with self._lock:
            before = self._seen.get(name)
            if agent is None:  # merged or gone: the tasks that waited on it may now proceed
                self._forget(name)
                self.touch(self._dependency_touched(self._dependents(name), name), observed)
                return
            if name in self._branches_unheld:
                self._branches_unheld.discard(name)
                self._link_branches()  # the record lands the link, which derives the task
            regated = self._watch(name, agent)
            repaired = name in self._lint_held and self._lint_held[name] != _lint_record(agent)
            if repaired:
                del self._lint_held[name]
                self._refused.pop(name, None)
            rearmed = agent["state"] in self._timed_lanes and tuple(
                criteria.expect_dates(agent["start_criteria"])
            ) != self._dates.get(name, ())
            waits = self._waits.get(agent["state"], {})
            pushable = bool(_COMMENTED.intersection(waits))  # a comment leaves the view as it was
            if before == (now := _view(agent)) and not (repaired or rearmed or regated or pushable):
                return
            if before == now and (pushable or regated):
                # a comment or a changed gate is no digest fact: a settled Waiting task derives again to read it
                self._unsettle([name])
            self._index(agent)
            lane = before is None or before[0] != now[0]
            if now[0] != self._feed.roles.working:
                self._released_visit.discard(name)
            events = [TaskTouched(name, Trigger.ON_ENTRY, now[0])] if lane else []
            if before is not None and lane:
                events.append(TaskTouched(name, Trigger.ON_EXIT, before[0]))
            if not lane:
                events.append(TaskTouched(name, Trigger.ON_SUBSTATE_CHANGE, "record"))
            if before is None or before[0] != now[0]:
                self._tried.pop(name, None)
                self._unready_logged.pop(name, None)
                working = self._feed.roles.working
                # the launch, revive or release resume of a move in waits for room across the record change telling of it
                verb = self._waiting_verb(name)
                owed = verb in (_LAUNCH, "revive") or self._memory.has(name, "release_due")
                # the scheduler may read a task's move into Ready before this actor does: that move keeps its pick
                if not (now[0] == working and owed) and not self._picked_in(name, now[0]):
                    self._stop_waiting(name, verb)  # a start kept since that read is its sender's
                if before is not None and before[0] == working:
                    self.capacity_changed()  # the task left In Progress: its slot is free
                kept: dict[str, Any] = {} if now[0] == working else {"busy": None, "resumes": None, "revive": None}
                roles = self._feed.roles
                if before and before[0] == roles.attention and (spent := derivation.answer_key(agent)) is not None:
                    kept["spent_answer"] = spent
                elif now[0] == roles.attention and derivation.answer_key(agent) is None:
                    kept["spent_answer"] = None  # a new ask may be answered in the words of the last
                kept["parked_out"] = (
                    True
                    if before and now[0] == roles.waiting and before[0] in (self._review, roles.attention)
                    else None
                )  # a park out of Review or Needs attention: its release resumes the work, not the pull request
                kept["reviewed"] = self._heads(agent) if "phase_resumed" in self._waits.get(now[0], {}) else None
                self._memory.keep(name, **kept)
            if before is None or (before[0], before[3]) != (now[0], now[3]):
                events += self._dependency_touched(self._dependents(name), name)
            if before is not None and lane and now[0] == self._feed.roles.done:
                self._wake_citing(name)
            self.touch(events, observed)

    def _wake_citing(self, name: str) -> None:
        """Wake the holder of each Needs attention task whose reason names `name`, which just reached Done: the blocker
        it names may be fixed, so the holder re-checks it, then resumes or re-parks with a current reason."""
        cited = re.compile(rf"(?i)(?<![\w-]){re.escape(name)}(?!\d)")
        attention = self._feed.roles.attention
        for other in [other for other, (lane, *_) in self._seen.items() if lane == attention]:
            agent = self._feed.task(other, lean=True)
            if not (agent and cited.search(derivation.question(agent))):
                continue
            why = (
                f"{name} is Done and the Needs attention reason names it: re-check that blocker, then resume or re-park"
            )
            if not self._wake_holder(other, "FEEDBACK", why):
                logger.warning("task actor: the log refused the re-check wake of %s: its holder was not told", other)

    def _moved(self, data: dict[str, Any]) -> None:
        with self._lock:
            self._exit_phase(data["id"])
            self._settle_awaited(data["id"])
            self._settle_busy(data)
            agent = self._feed.task(data["id"], lean=True)
            if agent and "phase_resumed" in self._waits.get(agent["state"], {}):
                self.touch([TaskTouched(data["id"], Trigger.ON_SUBSTATE_CHANGE, "phase_resumed")])

    def _exit_phase(self, task: str) -> None:
        """Send the exit event of the phase `task` is in when that phase's skill machine sits in the state its link exits
        on. A skill machine the current phase does not link never counts, so a late final event of an earlier phase's
        skill advances nothing."""
        exited = self._memory.of(task).get("exited") or {}
        for parent, links in self._links.items():
            if due := self._exit_due(parent, links, task, exited):
                phase, event, sent = due
                exited[parent] = sent
                target = self._moves.get((phase["state"], event)) if parent == BOARD else None
                if target:  # the Board's lane is the task's status: the exit is that write, not an event beside it
                    self._memory.keep(
                        task, exited=exited
                    )  # a transient refusal clears it (`_write`), so the next pass goes again
                    landed = self._write(
                        task,
                        target,
                        f"{phase['state']} phase exited on {event}",
                        self._clock(),
                        phase["state"],
                        event=event,
                    )
                    exited = self._memory.of(task).get("exited") or {}  # a transient refusal cleared the marker
                    if not landed and BOARD in exited:  # the rules refused it, which the record must not remember
                        self._exit_refused[task] = exited.pop(BOARD)
                        self._memory.keep(task, exited=exited or None)
                else:
                    self._advance(parent, task, event)  # a refused or lost send leaves no marker: the exit goes again
                    self._memory.keep(task, exited=exited)

    def _exit_owed(
        self, task: str, memory: Mapping[str, Any] | None = None, agent: dict[str, Any] | None = None
    ) -> bool:
        """Whether `task` owes a phase exit, read without the lock: the sweep takes the lock only for a task that does. A
        `memory` and `agent` the sweep read with the rest stand for the reads of its own; `_exit_phase` reads them again."""
        exited = (self._memory.of(task) if memory is None else memory).get("exited") or {}
        return any(self._exit_due(parent, links, task, exited, agent) for parent, links in self._links.items())

    def _exit_due(
        self,
        parent: str,
        links: Sequence[Mapping[str, Any]],
        task: str,
        exited: Mapping[str, Any],
        agent: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any], str, list[Any]] | None:
        """The phase `task` is in under `parent`, its exit event and the marker that exit leaves, when it is not sent yet."""
        phase = self._phase(parent, task, agent)
        event = self._exit_event(links, phase, task) if phase else None
        if phase and event:
            sent = [phase["state"], phase["steps"], event]
            if exited.get(parent) != sent and (parent != BOARD or self._exit_refused.get(task) != sent):
                return phase, event, sent
        return None

    def _phase(self, parent: str, task: str, agent: dict[str, Any] | None = None) -> dict[str, Any] | None:
        """The phase `task` is in under lifecycle machine `parent`: the machine's placement, or the Board's lane, whose
        visit is told apart by when the task entered it (`since`, which a skill placement must not precede)."""
        if parent != BOARD:
            return self._feed.machine_task(parent, task)
        agent = agent or self._feed.task(task, lean=True)
        entered = derivation.entered(agent) if agent else 0.0
        return {"state": agent["state"], "steps": entered, "since": entered} if agent else None

    def _exit_event(self, links: Sequence[Mapping[str, Any]], phase: Mapping[str, Any], task: str) -> str | None:
        for link in links:
            placed = self._feed.machine_task(link["machine"], task) if link["state"] == phase["state"] else None
            if placed and placed["active"] >= phase.get("since", 0.0) and link["exits"].get(placed["state"]):
                return self._route(link, task) or link["exits"][placed["state"]]
        return None

    def _sequence(self, agent: Mapping[str, Any]) -> Sequence[str]:
        """The phases of `agent`: the row its `kind` field names (`decide`, `one-off`), else its type's row, else
        `default`; the same lookup as `temporal_runner.sequences.phases`, which this package cannot import."""
        return (
            self._sequences.get(agent.get("kind") or "")
            or self._sequences.get(agent.get("type", "").lower())
            or self._sequences.get("default", ())
        )

    def _route(self, link: Mapping[str, Any], task: str) -> str | None:
        """The event of the link's route to the phase after it in the sequence of `task` (its kind's row, else its type's), when the link draws one."""
        sequence = self._sequence(self._feed.task(task, lean=True) or {})
        following = sequence[sequence.index(link["state"]) + 1 :][:1] if link["state"] in sequence else ()
        return link.get("routes", {}).get(following[0]) if following else None

    def _restored_checkpoint(self) -> dict[str, str]:
        """The digests the checkpoint kept, or none when it is missing, unreadable or taken under other waits and moves:
        a start then derives every open task."""
        if self._log is None:
            return {}
        try:
            kept = self._log.checkpoints.held(CHECKPOINT)
        except Exception:  # the actor runs without the checkpoint a read cannot give: a notice, never a refused start
            logger.exception("task actor: cannot read the checkpoint")
            return {}
        if not isinstance(kept, dict) or kept.get("rules") != self._rules or not isinstance(kept.get("facts"), dict):
            return {}
        return {str(name): str(digest) for name, digest in kept["facts"].items()}

    def checkpoint(self) -> None:
        """Keep the digests of the facts each task was last derived on, when they changed since the last save."""
        if self._log is None:
            return
        with self._lock:
            facts = dict(self._derived)
        if facts == self._kept:
            return
        try:
            self._log.checkpoints.save(CHECKPOINT, 0, {"rules": self._rules, "facts": facts})
        except Exception:  # the next save keeps it; a database error is a notice, not part of the derivation
            logger.exception("task actor: cannot keep the checkpoint")
            self._derived_moved.set()
        else:
            self._kept = facts

    def _keep_checkpoint(self, stop: StopEvent) -> None:
        """Save the checkpoint `_CHECKPOINT_DEBOUNCE_S` after its facts change, and once more on a stop."""
        save_on_change(stop, self._derived_moved, self.checkpoint, _CHECKPOINT_DEBOUNCE_S)

    def _unchanged(self, name: str, known: Mapping[str, dict[str, Any]] | None = None) -> bool:
        """Whether the task's facts digest to what it was last derived on; when they do, arm its deadline, the one thing
        a derivation leaves in memory that nothing else rebuilds at start. `known` holds the tasks read in one batch, by
        id: a task or dependency in it is not read again."""
        agent = (known or {}).get(name) or self._feed.task(name, lean=True)
        if agent is None or self._derived.get(name) != self._digest(agent, known):
            return False
        self._arm(name, agent, known)
        return True

    def _digest(self, agent: dict[str, Any], known: Mapping[str, dict[str, Any]] | None = None) -> str:
        """A digest of every fact a derivation of the task reads: its record, its dependencies' lanes and checked
        criteria, the state of each pull request it cites, and whether its deadline has passed."""
        name = agent["id"]
        dependencies = []
        for dependency in agent["dependencies"]:
            other = (known or {}).get(dependency) or self._feed.task(dependency, lean=True)
            dependencies.append((dependency, self._cleared(dependency), other and _view(other)))
        pulls = [(url, self._pull_state(url)) for url in agent["prs"]]
        timed = agent["state"] in self._timed_lanes
        deadline = derivation.deadline(self._ported(known), agent) if timed else None
        facts = (
            name,
            _view(agent),
            _lint_record(agent),
            agent.get("type"),
            dependencies,
            pulls,
            agent.get("entered") if timed else None,
            bool(deadline and deadline[0] <= self._wall()),
            sorted(self._heard.get(name, ())),
        )
        return hashlib.sha1(repr(facts).encode(), usedforsecurity=False).hexdigest()[:16]

    def _unsettle(self, names: Iterable[str]) -> None:
        """Drop the tasks' settled digests, so the next touch derives each, and the checkpoint keeps none of them."""
        for name in names:
            self._derived.pop(name, None)
        self._derived_moved.set()

    def _forget(self, name: str) -> None:
        self._derived.pop(name, None)
        self._derived_moved.set()
        for url in self._seen.pop(name, ("", (), (), ()))[2]:
            self._by_pr.get(url, set()).discard(name)
        self._tried.pop(name, None)
        self._lint_held.pop(name, None)
        self._refused.pop(name, None)
        self._refused_moves.discard(name)
        self._exit_refused.pop(name, None)
        self._released_visit.discard(name)
        self._entered_end.pop(name, None)
        self._unread_settles.discard(name)
        self._unready_logged.pop(name, None)
        self._deadlines.cancel(name)
        self._deadlines.cancel(_STARTED + name)
        self._deadlines.cancel(_RETRY + name)
        self._retrying.pop(name, None)
        self._dates.pop(name, None)
        self._unwatch(name)

    def _dependents(self, name: str) -> set[str]:
        return {
            other
            for other, (_, dependencies, *_) in self._seen.items()
            if name in map(self._feed.current_id, dependencies)
        }

    def pulls_changed(self) -> None:
        """Re-derive the tasks whose pull requests read differently since the last call; the server calls it after each
        projection of the pull request store."""
        observed = self._clock()
        with self._pressing(), self._lock:
            touched = self._read_pulls()
            if self._store.rev != self._store_rev:  # a pin bump is no pull request any task cites
                self._store_rev = self._store.rev
                touched |= self._pin_held
            self.touch(self._webhooks(touched, "pull requests projected"), observed)

    def _adopt(self, waits: Mapping[str, Mapping[str, str]]) -> None:
        """Derive on `waits` from here on."""
        self._waits = waits
        #: The lanes that wait on the service level expectation.
        self._timed_lanes = {lane for lane, facts in waits.items() if "overdue" in facts}
        #: The lanes that wait on their tasks' dependencies, whose derivation flags a wait nothing ends.
        self._sweep_lanes = {lane for lane, facts in waits.items() if "deps_done" in facts}
        #: The lanes that wait on a task's Start Criteria.
        self._gated_lanes = {lane for lane, facts in waits.items() if "criteria_met" in facts}
        #: Digest of the waits, moves and sequences the checkpoint is valid under.
        self._rules = _rules_digest(waits, self._moves, self._sequences)

    def _reread_watches(self) -> None:
        """Take the watches a policy write left, and keep every open task to derive on them: none when unchanged.

        Every settled digest goes with the old watches, so the start recovery derives a task not yet indexed."""
        if isinstance(self._watches, Watches):
            self._watches.reread()
        waits = dict(self._watches)
        if repr(waits) == repr(self._waits):  # a reorder changes which fact wins, which `==` would not see
            return
        self._adopt(waits)
        self._rewatch.update(self._seen)
        self._kept = {}  # the next save keeps the facts under these watches' digest
        self._unsettle(list(self._derived))

    def policy_written(self) -> None:
        """Derive again, after a policy write, every open task when the watches changed, else the tasks whose move the
        board refused, as the write may have dropped the rule that did; the server calls it once the board judges by the
        rules the write left."""
        with self._pressing(), self._lock:
            exits = list(self._exit_refused)
            self._exit_refused.clear()
            for name in exits:
                self._exit_phase(name)
            self._reread_watches()
            self._rederive(set(self._refused_moves).difference(self._rewatch))
        for name in sorted(self._rewatch):  # the whole board, so one hold of the lock each, as the start recovery takes
            self._yield()
            with self._lock:
                if agent := self._feed.task(name, lean=True):
                    self._watch(name, agent)
                    self._rederive([name])
                self._rewatch.discard(name)  # only once installed, so a raise leaves it for the retry

    def _rederive(self, names: Collection[str]) -> None:
        for name in names:
            self._tried.pop(name, None)  # a move is not sent twice on the same facts, and only the policy changed
        self.touch(TaskTouched(name, Trigger.ON_POLICY_REVISED, "policy written") for name in names)

    def merge_received(self, received_at: float) -> None:
        """Re-derive the tasks whose pull requests changed, on the caller's thread: the merge webhook received at
        `received_at` (wall time) moves its task without waiting on the save follower, a projection or older deliveries,
        any of which may still land the move first. A failure is logged, never raised to the consumer."""
        observed = self._clock()
        with self._events:
            self._merging += 1
        try:
            with self._pressing(), self._lock:
                self._merge_lock_wait.observe(self._clock() - observed)
                self._merge_receipt_lock.observe(max(0.0, self._wall() - received_at))
                self.touch(self._webhooks(self._read_pulls(), "merge webhook"), observed)
        except Exception:
            logger.exception("task actor: cannot derive the tasks of a merge webhook")
        finally:
            with self._events:
                self._merging -= 1
                self._events.notify_all()

    def _derive_main_readers(self) -> None:
        """Re-derive every open task whose checks read main's health (`_reads_main`), on the caller's thread. A failure is
        logged, never raised to the consumer."""
        observed = self._clock()
        try:
            with self._pressing(), self._lock:
                names = [name for name in self._seen if self._reads_main(name)]
                self._unsettle(names)  # main's health is no fact a digest holds
                self.touch(self._webhooks(names, "main checks run"), observed)
        except Exception:
            logger.exception("task actor: cannot derive the tasks that read main's health")

    def _reads_main(self, name: str) -> bool:
        """Whether the task owns a failure or waits on a task that does: the two checks that read main's health."""
        return self._owns_failure(name) or any(map(self._owns_failure, self._seen[name][1]))

    def _link_branches(self) -> set[str]:
        """Link each pull request seen once whose branch names an open task and that no task links: a task's session
        asks for no link when another opened the pull request, or the task is not held. A task may deliver several."""
        keys, linked = self._feed.keys, set[str]()
        if keys is None:
            return linked
        for record in self._store.find(held_only=True, bodies=False):
            url = f"https://github.com/{record['repo']}/pull/{record['number']}"
            if url in self._branches_read or url in self._by_pr:
                continue
            name = keys.for_branch(record.get("headRefName"))
            if name in self._branches_unheld:
                continue
            if name is not None and not self._feed.is_open(name):
                self._branches_unheld.add(name)  # the task may be created after its pull request
                continue
            self._branches_read.add(url)
            if name is not None and not self._feed.is_done(name):  # a finished task's branch is a reused one
                self._link(name, url)
                linked.add(name)
        return linked

    def _link_incident_fixes(self) -> set[str]:
        # A fix shipped without deliver: no task links it and its branch names none, so its title pairs it with the
        # open incident owner it names, when it merged since the incident opened.
        keys, linked = self._feed.keys, set[str]()
        if keys is None:
            return linked
        for record in self._store.find(state="MERGED", held_only=True, bodies=False):
            url = f"https://github.com/{record['repo']}/pull/{record['number']}"
            if not record["mergedAt"] or url in self._by_pr or url in self._titles_linked:
                continue
            if keys.for_branch(record.get("headRefName")) is not None:  # the branch's task owns it
                continue
            # only the tasks the title names are read, so a pull request update never costs a board read
            for name in {match[0] for match in keys.key.finditer(record["title"])}:
                scope = self._incident_scope(self._feed.task(name, lean=True))
                # an incident recorded before the open time was kept takes any merge
                if scope and epoch(record["mergedAt"]) >= scope.get("at", 0):
                    self._link(name, url)
                    self._titles_linked.add(url)
                    linked.add(name)
        return linked

    def _read_pulls(self) -> set[str]:
        """The tasks linking a pull request whose state changed since it was last read."""
        touched = self._link_branches() | self._link_incident_fixes()
        for url, names in tuple(self._by_pr.items()):
            if self._pull_states.get(url) != (state := self._pull_state(url)):
                self._pull_states[url] = state
                touched |= names
        return touched

    def _record(self, url: str) -> dict[str, Any] | None:
        return self.reads.record(url)

    def _hand_in(self, url: str, why: str, settle: Callable[[], bool | None] = lambda: None) -> None:
        """Run `settle` and derive the tasks citing `url` once a read made off the lock has its answer, unless `settle`
        says the answer changed nothing."""
        try:
            with self._pressing(), self._lock:
                if self._noticing_ended:  # a move made after the notices close would miss its hook
                    return
                if settle() is False:
                    return
                self._pull_revision += 1
                self._pull_states[url] = self._pull_state(url)
                if not self._noticing_ended:  # a move made after the notices close would miss its hook
                    self.touch(self._webhooks(sorted(self._by_pr.get(url, ())), why))
        except Exception:  # touch derives under the lock and may raise
            logger.exception("task actor: cannot derive the tasks of %s on its %s", url, why)

    def _own_prs(self, agent: dict[str, Any]) -> list[str]:
        return agent["delivered"]

    def _ended_unproved(self, agent: dict[str, Any]) -> bool | None:
        # None while an own pull request is open or unread; else whether no lifecycle rule takes the task:
        # none proves the work since its work floor and every merge has a time
        records = [self._record(url) for url in self._own_prs(agent)]
        if not records or not all(record and record["state"] in TERMINAL for record in records):
            return None
        return derivation.pr_terminal(self._port, agent) is None and all(
            record["mergedAt"] or record["state"] != "MERGED" for record in records if record
        )

    def _pull_state(self, url: str) -> tuple[str, str | None, bool, str, str, str, str, int]:
        record = self._record(url)
        if record is None:
            return "", None, False, "", "", "", "", 0
        return (
            record["state"],
            record["mergeSha"],
            record["isDraft"],
            record["headRefOid"],
            record["mergeable"],
            checks_verdict(
                record["state"], record["checks"], record["headRefOid"], record["rollup"], record["requiredChecks"]
            ),
            record.get("updatedAt") or "",
            record["threads"],
        )

    def _heads(self, agent: dict[str, Any]) -> dict[str, str]:
        """The head of each own pull request of the task the store holds."""
        records = {url: self._record(url) for url in self._own_prs(agent)}
        return {url: record["headRefOid"] for url, record in records.items() if record}

    def touch(self, events: Iterable[TaskTouched], observed: float | None = None) -> set[str]:
        """The one entry every trigger source derives through, under the lock: derive each task touched once, in name
        order but those a webhook touched citing a merged pull request first, as their move is the one a merge waits
        for. Say which tasks moved to another lane."""
        events = list(events)
        observed = self._clock() if observed is None else observed
        webhook = {each.task for each in events if each.trigger == Trigger.ON_WEBHOOK}

        def merged(name: str) -> bool:
            urls = self._seen[name][2] if name in webhook and name in self._seen else ()
            return any((record := self._record(url)) and record["state"] == "MERGED" for url in urls)

        names = sorted({each.task for each in events}, key=lambda name: (not merged(name), name))
        with self._metrics:
            for each in events:
                lane = self._seen.get(each.task, ("",))[0]
                self._touches[lane, each.cause if each.cause in _TOUCH_SOURCES else each.trigger.value] += 1
        with self._feed.pinned_rows():
            return {name for name in names if not self._waiting_unchanged(name) and self._derive(name, observed)}

    def _waiting_unchanged(self, name: str) -> bool:
        """Whether a Waiting task's facts digest to what it was last derived on, so touching it again has nothing to derive."""
        return self._seen.get(name, ("",))[0] == self._feed.roles.waiting and self._unchanged(name)

    @staticmethod
    def _webhooks(names: Iterable[str], cause: str) -> list[TaskTouched]:
        return [TaskTouched(name, Trigger.ON_WEBHOOK, cause) for name in names]

    @staticmethod
    def _dependency_touched(names: Iterable[str], cause: str) -> list[TaskTouched]:
        return [TaskTouched(name, Trigger.ON_SUBSTATE_CHANGE, cause) for name in names]

    def _derive(self, name: str, observed: float) -> bool:
        """Derive the task's waits, time the derivation, and note the facts it settled on for the checkpoint. Say whether
        it moved the task to another lane."""
        self._feed.repin()
        agent = self._feed.task(name, lean=True)
        if agent is None:
            return False
        if self._seen.get(name, ("",))[0] != agent["state"]:  # a task unseen is one reopened out of the archive
            if name not in self._catching_up:  # a feed still behind after the catch-up re-derives on its next event
                self._catching_up.add(name)
                try:
                    self._changed(
                        {"id": name, "agent": agent}
                    )  # its change event, still queued behind the lock's other work
                finally:
                    self._catching_up.discard(name)
            return False
        digest = self._digest(agent)
        self._hooked = self._unsettled = False
        if self._faults.get(name, (agent["state"],))[0] != agent["state"]:
            self._faults.pop(name)  # the task left the faulted lane: a fault met again on its return is written again
        started = self._clock()
        try:
            moved = self._derive_waits(name, agent, observed, digest)
        except Exception as error:
            moved = self._fault(agent, "derive", error)
        finally:
            self._timed_derive(agent["state"], self._hooked, self._clock() - started)
        self._feed.repin()
        self._settle_awaited(name)
        if self._unsettled or name in self._pin_held or name in self._refused_moves:
            self._derived.pop(name, None)  # its hold, failure or refusal can end with no fact of the task changing
        else:
            self._derived[name] = digest
        self._derived_moved.set()
        return moved

    def _timed_derive(self, lane: str, hooked: bool, seconds: float) -> None:
        with self._metrics:
            histogram = self._derive_seconds.setdefault((lane, hooked), Histogram(SLOW_BUCKETS_S))
        histogram.observe(seconds)

    def _derive_waits(self, name: str, agent: dict[str, Any], observed: float, digest: str) -> bool:
        """Write the first move the task's lane waits on whose fact holds, and say whether one was written. A move already
        tried on these facts (`digest`), or one the board refuses, leaves the next fact its turn: a Waiting task whose
        return to Review is refused still reaches Ready, and a move skipped is tried again once the facts digest changes. A
        transient refusal ends the pass instead: its facts are stale, so a later fact (a closed pull request's ask) must
        not win over the change that raced it (an archive request)."""
        self.derivations[name] += 1
        self._arm(name, agent)
        frozen = agent.get("frozen")
        if agent["state"] in self._sweep_lanes and not frozen and (reasons := self._stuck(agent)):
            self._note_hold(agent, reasons, FLAGGED)
        waits = self._waits.get(agent["state"], {})
        if frozen:  # a frozen task keeps its lane: only a request to freeze it again or to lift the freeze is read
            waits = {fact: event for fact, event in waits.items() if fact in _FREEZES}
        # An archive request outranks every release: a dependent stripped of an archived dependency still archives.
        waits = dict(sorted(waits.items(), key=lambda wait: wait[0] != "archive_requested"))
        if "overdue" in waits and (released := self._release_dead(agent, digest)) is not None:
            return released  # a dead wait is released at detection, before any release it would block
        if "archive_requested" in waits and (dropped := derivation.archive_dropped(self._port, agent)):
            self._answer_request(agent, dropped, digest)
        if "landed_requested" in waits and (refused := derivation.landed_refused(self._port, agent)):
            self._answer_request(agent, refused, digest)
        for fact, event in waits.items():
            target = self._moves.get((agent["state"], event))
            if fact in _RESUMES:  # started work resumes where it was; the rest is picked up again
                roles = self._feed.roles
                target = self._moves.get(
                    (agent["state"], f"{event}:{roles.working if self._started(name) else roles.ready}")
                )
            try:
                held = FACTS.get(fact, lambda *_: None)(self._port, agent)
                if held is not None and fact in _ASKS and derivation.answer_to(agent, held[1]) is not None:
                    continue
            except Exception as error:
                return self._fault(agent, f"fact {fact}", error)
            if held is None:
                continue
            idle = fact == "deps_unresolved" and derivation.idle_escalated(agent)
            if (
                fact == "deps_unresolved"
                and target
                and self._feed.roles.outranks(agent["state"], target)
                and derivation.question(agent)
                and not idle
            ):
                continue  # the lane outranks the one the dependency leads to and its question is pending: a park drops the question
            evidence, comment = held
            if fact == "move_requested":
                event = f"{event}:{derivation.requested_lane(self._port, agent)}"  # the edge's own id, in the lookup and the History
                target = self._moves.get((agent["state"], event))
            if target is None or (self._is_closed(target) and event != "ARCHIVE"):
                return self._fault(agent, f"move {event}", self._no_move(agent["state"], event, target))
            released = target == self._feed.roles.working and agent["state"] == self._feed.roles.waiting
            reserved = released and fact not in _OWN_ENTRIES  # only this pass's own reservation is its to give back
            if reserved and self._park_on_covering(name):  # before it moves in to park again
                return False
            if reserved and not self._session_live(name) and not self._room(name, "resume", reserve=True):
                logger.info("task actor: %s is released and stays in Waiting for room for its session", name)
                self._unsettled = True  # `capacity_changed` derives it again once room frees
                return False
            if reserved:
                self._admitted.add(name)  # its slot is reserved: `_release` asks for none
            sent = (agent["state"], event, evidence, digest)
            if self._tried.get(name) == sent:
                if reserved:
                    self._unreserve(name)
                continue
            self._tried[name] = sent
            changes = derivation.stale(self._port, agent) if fact.startswith("deps_done") else {}
            if idle:  # the wait replaces the actor's own question: a stored ask would send the task back after it
                changes = {"needsAttention": "", "ask": None}
            if target == agent["state"]:  # a stay: a ready pull request is enqueued, any other fact holds the lane
                if reserved:
                    self._unreserve(name)
                if fact in _FREEZES:
                    self._freeze(agent, fact)
                return False
            merge = derivation.latest_merge(self._port, agent) if fact in _MERGE_FACTS else None
            merged, record = merge if merge else (None, None)
            roles = self._feed.roles
            start = (
                fact == "move_requested"
                and target == roles.working
                and agent["state"] != roles.waiting
                and not agent["assignee"]
                and bool(agent["model"])
            )
            if self._write(
                name,
                target,
                comment,
                observed,
                source=agent["state"],
                stale=changes,
                merged=merged,
                timed=self._merge_after_entry(agent, merged),
                received=self._store.merge_webhook_at(record["repo"], record["number"]) if record else None,
                start=start,
                event=event,
                answer=evidence if fact == "answer_recorded" else "",
                session=derivation.answer_session(agent) if fact == "answer_recorded" else "",
            ):
                if fact == "operator_pushback" and not self._wake_holder(name, "FEEDBACK", evidence):
                    logger.warning("task actor: the log refused the feedback wake of %s: its holder was not told", name)
                return True
            if reserved:
                self._unreserve(name)
            if self._tried.get(name) != sent:
                return False  # the file changed under a transient refusal: the next pass judges it anew, no later fact
        if agent["state"] == self._feed.roles.working:
            self._log_unready(agent)
        return False

    def _release_dead(self, agent: dict[str, Any], digest: str) -> bool | None:
        """Release a Waiting task whose wait can never end, with no ask: a dependency the board holds in no store or
        archived is dropped. None while the wait is live; else whether a release was written."""
        name = agent["id"]
        lost = derivation.lost(self._port, agent)
        if not lost:
            return None
        sent = (agent["state"], "dead", tuple(lost), digest)
        if self._tried.get(name) == sent:
            return False
        self._tried[name] = sent
        kept = [dependency for dependency in agent["dependencies"] if dependency not in lost]
        written = self._apply(name, {"dependencies": kept}, f"Dropped dead dependency: {'; '.join(lost.values())}.")
        if not written.ok:
            logger.warning("task actor: the dead dependency of %s was not dropped: %s", name, written.output)
            self._refused_by(written)
            if written.transient:
                self._unsettled = True
                self._tried.pop(name, None)  # tried again on the next derivation
        return written.ok

    def _answer_request(self, agent: dict[str, Any], text: str, digest: str) -> None:
        """Answer a request the actor carries out nothing of (an archive a merged pull request dropped, a landed-elsewhere
        close that lands nothing) with one comment, once per facts `digest`."""
        name, asked = agent["id"], self._request(agent)
        sent = ("answered", text, digest)
        if asked is None or self._tried.get(name) == sent:
            return
        self._tried[name] = sent
        with settling(asked.version):
            written = self._apply(name, {}, text)
        if not written.ok:
            logger.warning("task actor: the request of %s was not answered: %s", name, written.output)
            if written.transient:
                self._unsettled = True
                self._tried.pop(name, None)
            else:
                self._refused_by(written)

    def _freeze(self, agent: dict[str, Any], fact: str) -> None:
        """Carry out a request to freeze the task or to lift its freeze, or answer it with one comment when the freeze or
        its requester forbids it. Freezing is open to the operator and to an agent on a task a session started; lifting it
        to the operator and the requester the freeze names."""
        name, frozen = agent["id"], agent.get("frozen") or {}
        freezing = fact == "freeze_requested"
        if (asked := self._request(agent)) is None:
            return
        who, reason = asked.by or "unknown", asked.reason
        changes: dict[str, Any] = {}
        if freezing and frozen:
            text = f"Freeze refused: {name} is already frozen by {frozen['by']}: {frozen['reason']}."
        elif freezing and who != OPERATOR and not self._port.started(name):
            text = (
                f"Freeze refused: {name} was never started, and a freeze is not an intake hold. Put a suggestion in the "
                "digest, or park a design question in Needs attention (`backlog-task park --question`)."
            )
        elif freezing:
            at = datetime.fromtimestamp(self._wall(), _FREEZE_ZONE).strftime("%Y-%m-%d %H:%M")
            changes = {"frozen": {"by": who, "at": at, "reason": reason}}
            text = f"Frozen by {who}: {reason}"
        elif not frozen:
            text = f"Unfreeze refused: {name} is not frozen."
        elif refusal := unfreeze_refusal(
            name, frozen, who, started=self._started(name), gone=self._session_gone(freezer_session(frozen))
        ):
            text = f"Unfreeze refused: {refusal}."
        else:
            changes = {"frozen": {}}
            text = f"Unfrozen by {who}: lifted the freeze by {frozen['by']}: {frozen['reason']}"
        with settling(asked.version):  # the freeze keeps the lane, so the answer is the request's own end
            written = self._apply(name, changes, text)
        if not written.ok:
            logger.warning("task actor: the %s of %s was not written: %s", fact, name, written.output)
            if written.transient:  # not a refusal: the next pass carries the request out
                self._unsettled = True
                self._tried.pop(name, None)
            else:
                self._refused_by(written)

    def _log_unready(self, agent: dict[str, Any]) -> None:
        """Log once per change the condition that keeps a working task's open pull request from being ready."""
        reasons = derivation.unready(self._port, agent)
        if reasons is None:
            self._unready_logged.pop(agent["id"], None)
            return
        name = agent["id"]
        if self._unready_logged.get(name) == reasons:
            return
        self._unready_logged[name] = reasons
        logger.info("task actor: %s has a pull request that is not ready: %s", agent["id"], reasons)

    def working(self) -> list[str]:
        """The open tasks in the working or attention lane, whose holders `follow_holder_idle` checks for a settle or an end
        while down."""
        roles = self._feed.roles
        with self._lock:
            return [
                agent["id"] for agent in self._feed.open_tasks(()) if agent["state"] in (roles.working, roles.attention)
            ]

    def reviewing(self) -> list[str]:
        """The open tasks in the review lane, whose holders `follow_holder_idle` checks for an end while down."""
        with self._lock:
            return [agent["id"] for agent in self._feed.open_tasks(()) if agent["state"] == self._review]

    def parked(self) -> list[str]:
        """The tasks the feed holds in the attention or done lane, and the Done tasks archived in the last day (the board
        archives a task as it completes, so none sits open in Done), which `follow_holder_idle` reads as parked when a
        move into the working lane is the first it hears of them: a reopen from Done after a restart resumes its holder.
        A release from Waiting resumes through the actor's own release wake."""
        roles = self._feed.roles  # the feed alone: read at the follower's start, never waiting on the actor's indexing
        open_ = [agent["id"] for agent in self._feed.open_tasks(()) if agent["state"] in (roles.attention, roles.done)]
        return open_ + self._feed.settled_ids()

    def parked_since(self) -> dict[str, float]:
        """The tasks in the attention lane, with when each entered it: `follow_holder_idle` reads a dispatch published since
        as one the actor may not have heard."""
        feed = self._feed
        return {
            agent["id"]: agent["entered"]
            for agent in feed.open_tasks(("entered_at",))
            if agent["state"] == feed.roles.attention
        }

    def entered_parked(self) -> dict[str, float]:
        """The In Progress tasks whose last lane change came from the attention or done lane, with when it came: a holder not
        heard since that move was never woken by it when the move landed while the server restarted, since no lane event
        is read again after one. `follow_holder_idle` reads them once its actor is indexed."""
        roles = self._feed.roles
        from_lanes = {role for role in (roles.attention, roles.done) if role}
        with self._lock:
            return {
                agent["id"]: agent["entered"]
                for agent in self._feed.open_tasks(("previous", "entered_at"))
                if agent["state"] == roles.working and agent.get("previous") in from_lanes
            }

    def closed(self) -> list[str]:
        """The open tasks in an `end_lanes` lane but Ready, and, when `archived` is one, the tasks archived from any lane in
        the last day (by archive time, which an edit to an archived task never moves), whose holders `follow_holder_idle`
        checks for a settle while down, so a move into the lane that the actor missed still ends the session."""
        ready = self._feed.roles.ready
        with self._lock:
            open_ = [
                agent["id"]
                for agent in self._feed.open_tasks(())
                if agent["state"] in self._end_lanes and agent["state"] != ready
            ]
            return open_ + (
                sorted(self._feed.archived_today_ids()) if self._feed.roles.final in self._end_lanes else []
            )

    def unstarted(self) -> list[str]:
        """The open tasks in the ready lane, whose dispatch `follow_holder_idle` replays when the actor was down for it."""
        roles = self._feed.roles
        with self._lock:
            return [agent["id"] for agent in self._feed.open_tasks(()) if agent["state"] == roles.ready]

    def answered_since(self, name: str, at: float) -> bool:
        """Whether the holder was nudged, or its closed-lane end launched, at or after `at`: a settle then (the Stop hook's
        second turn, which ends before the first settle's nudge returns) is answered by that nudge, and a second would wake
        the session twice; a settle before an end is answered by it, the busy session it kept settling again once idle. A
        nudge answers only an In Progress task, and its kept time answers across a restart."""
        with self._lock:
            agent = self._feed.task(name, lean=True)
            working = agent is not None and agent["state"] == self._feed.roles.working
            nudged = (working and self._memory.of(name).get("nudged")) or 0.0
            return max(nudged, self._ended.get(name, 0.0)) >= at

    def _mid_turn(
        self, name: str, woken: frozenset[str] = WOKE, passed: frozenset[str] = frozenset({_STOPPED})
    ) -> bool:
        # a stop apart, as `follow_holder_idle` reads it: a reply exported mid-turn stops too, and a real end settles
        trail = (self._feed.machine_task(HARNESS_MACHINE, name) or {}).get("trail") or []
        return next((step["event"] for step in reversed(trail) if step["event"] not in passed), "") in woken

    def session_moved(self, name: str, event: str, at: float | None = None) -> None:
        """The tail read harness `event`, which happened `at` (now when none), for `name`'s session: it is at work after a
        wake and until it stops, settles or ends. A tool or skill event older than its newest stop or settle was exported
        late and wakes nothing. A start answers the task's resume, so the next end is a loss of its own."""
        at = self._wall() if at is None else at
        with self._lock:
            if trails(event, at, self._quiet.get(name)):
                return
            if event in QUIETED:
                self._quiet[name] = max(at, self._quiet.get(name, at))
            if (
                event == _STOPPED
                and self._end is not None
                and name in self._entered_end
                and name not in self._stop_ends
            ):
                self._stop_ends.add(name)  # the session an end kept busy stopped: the end is its turn's, as a settle is
                self._queue(name, lambda: self._end_closed(name))
            if event in WOKE and name not in self._awake:
                self._memory.keep(name, slot_wanted=None)  # a holder seen working waits for no slot
            (self._awake.add if event in WOKE else self._awake.discard)(name)
            if event != DISPATCHED:  # a session sent to the task says nothing of the one at work
                (self._at_work.add if event in _AT_WORK else self._at_work.discard)(name)
            if event in _AT_WORK:
                self._lift_start_ask(name)
            if event in _PROMPTED:
                self._settles.pop(name, None)
                self._turns[name] = self._turns.get(name, 0) + 1
            elif event == _SETTLED:
                self._settles[name] = self._settles.get(name, 0) + 1
                if self._settles[name] > _BLOCKED_STOPS:
                    self._settles.pop(name)
                    turn = self._turns.get(name, 0)
                    self._queue(name, lambda: self._stop_looped(name, turn))
            if event == _SESSION_STARTED:
                self._memory.keep(name, resumed=None, release_due=None, revive=None, restarting=None)
                self._stop_waiting(name)  # its process runs: no start waits
                self._deadlines.cancel(_RETRY + name)  # the start a retry waits to send came
                self._retrying.pop(name, None)

    def _lift_start_ask(self, name: str) -> None:
        """Clear the ask of a start that failed, now that the task's holder is at work: it needs no operator answer, and
        a task parked on it returns to In Progress. An ask that replaced it is kept."""
        if name not in self._start_asked or not (asked := self._memory.of(name).get("start_ask")):
            return
        agent = self._feed.task(name, lean=True)
        attention, working = self._feed.roles.attention, self._feed.roles.working
        if (
            agent is None
            or working is None
            or agent["state"] not in (attention, working)
            or derivation.question(agent) != asked
        ):
            return
        cleared: dict[str, Any] = {"needsAttention": "", "ask": None}
        comment = "The start that failed no longer matters: its holder is at work."
        if agent["state"] == working:
            written = self._apply(name, cleared, comment)
            if not written.ok:  # the holder's next step tries again
                logger.warning("task actor: the start ask of %s was not cleared: %s", name, written.output)
                return
        elif not (event := self._event_into(attention, working, "RESUME")) or not self._write(
            name, working, comment, self._clock(), agent["state"], cleared, event=event, wake=False
        ):
            return
        self._start_asked.discard(name)
        self._memory.keep(name, start_ask=None)

    def _stop_looped(self, name: str, turn: int) -> None:
        """A turn's Stop hook blocked `_BLOCKED_STOPS` times with no prompt between: the task, if still In Progress, goes to
        Needs attention, as the session cannot end the turn the hook keeps resuming. A prompt since the count was met began
        another turn, which the blocked ones do not park."""
        with self._lock:
            agent = self._feed.task(name, lean=True)
            if agent is None or agent["state"] != self._feed.roles.working or self._turns.get(name, 0) != turn:
                return
            self._attend(
                name,
                f"its Stop hook blocked the turn {_BLOCKED_STOPS} times in a row",
                "is stuck on a blocking Stop hook",
                ask="Which hook blocks, and how do you clear it?",
            )

    def holder_settled(self, name: str, wait_ended: bool = False) -> None:
        """A session settled. A Needs attention task is only derived, so a finished one that asks the operator nothing
        closes (`criteria_checked`). A holder whose task has an open criterion (neither checked nor struck through) is nudged by
        `_nudge`, pull request or not. Any other In Progress task, a no-pull-request one included, whose holder is not busy
        (`confirm`) and that no event is awaited on has work left, so the actor nudges the same session with its
        phase machine's next step; the task stays In Progress and no clock runs. A settle an awaited event held runs again
        from the derivation that finds the wait ended, as the session that settled may never settle again, unless its holder
        is at work by then (a lens's end woke it): that holder settles anew. So does a settle the board could not read the
        task for, from the next derivation of it. The one nudge is the only one: a settle after it with no progress (a
        criterion checked or struck through, a phase or submachine event, a new head) moves the task to Needs attention
        naming the stall (`_stalled`), with its session kept, its profile unchanged and no restart, except a settle that an
        ended wait on checks or an awaited machine queued, which resets the count. The settle that would park first reads a
        ready open pull request of the task from GitHub and applies a merge (`_apply_unseen_merge`). A task whose own pull
        requests have all ended is never nudged while a lifecycle rule takes it; a reopened task's earlier merge is no such
        rule, so its holder is nudged to deliver the reopened work on a new pull request. A `confirm` that raises (the
        holder is busy) holds the task: the next move of a machine other than the harness settles it again, and the
        session's own activity ends the hold. A `nudge` that fails moves the task to Needs attention with the reason, as a
        holder whose nudge was lost settles no more; a holder no session can reach is resumed once as `holder_ended`
        resumes one."""
        if not wait_ended:
            self._apply_unseen_merge(name)  # the derivation below then reads the merge, and no park follows
        with self._lock:
            agent = self._feed.task(name, lean=True)
            self._memory.keep(name, awaited=None, resume_held=None, unreachable=None, busy=None)
            if agent is None and not self._feed.is_archived(name):
                self._unread_settles.add(name)
            else:
                self._unread_settles.discard(name)
            working = agent is not None and agent["state"] == self._feed.roles.working
            if not working:
                self._memory.keep(name, resumes=None, restarted=None, restart=None, revive=None, nudged=None)
                self._stop_unpicked(name)
                self._end_closed(name)
                if agent is None or agent["state"] != self._feed.roles.attention:
                    return
            if self._idle is None or agent.get("frozen"):  # a frozen task's session is halted, never idle
                return
            # the holder woke after this settle: its next settle answers, and this one closes nothing
            if name in self._awake:
                self._memory.keep(name, resumes=None, restarted=None, restart=None)  # a woken holder needs no restart
                return
            if awaited := self._awaits(agent, lenses=False):  # a lens in flight is `confirm`'s busy, not a hold
                self._memory.keep(name, awaited=awaited)
                self._arm_run_end(name)
                return
            if self._touch_settled(name, agent) or not working:
                return  # the lane facts moved the task (a ready pull request to Review), or it is the operator's to resume
            if (self._feed.task(name, lean=True) or {}).get("frozen"):
                return  # frozen while `touch` ran: its session is halted now, never idle
            answered = (
                agent.get("kind") == "decide"
                and (fresh := self._feed.task(name, lean=True)) is not None
                and derivation.answer_key(fresh) is not None
            )
            # a lifecycle rule takes a task whose own pull requests all ended, and a merge GitHub has not timed yet settles
            # on its next read; a reopened task's earlier merge leaves its holder the reopened work to deliver anew
            if self._ended_unproved(agent) is False:
                return
            opened = open_criteria(agent.get("criteria", ()))
            key = self._nudge_key(agent)
            if not opened:
                same, count = self._memory.resumes(name, key)
                if not same or wait_ended:  # an awaited CI result is the wake, not a settle with no progress
                    count = 0
                    # kept even when `confirm` finds the holder busy
                    self._memory.keep(name, resumes=self._memory.tally(key, 0))
        if answered and not opened and (agent.get("final_summary") or "").strip():
            return  # the answer and the final summary end a decide task whose criteria are all met; else its holder records it
        if opened:
            self._nudge(name, opened, key, wait_ended)
        else:
            self._nudge_step(name, key, count)

    def _touch_settled(self, name: str, agent: dict[str, Any]) -> bool:
        """Derive `name` at its holder's settle, which the rules that wait on one read; True when the task moved."""
        # a lens in flight means the holder has not settled: `confirm` holds it until the lens ends
        self._settling = "" if self._awaits(agent) else name
        try:
            return bool(self.touch([TaskTouched(name, Trigger.ON_IDLE, "session settled")]))
        finally:
            self._settling = ""

    def lane_entered(self, name: str, lane: str) -> None:
        """A task entered `lane`: its holder's session ends when the lane is one of `end_lanes`, which the reaper does once
        the session is idle; a session busy now is ended by `holder_settled` when it settles."""
        with self._lock:  # the board's read of the same move runs `_end_entered` under it
            self._end_entered(name, lane)
            unheld = lane == self._feed.roles.attention and self._port.holder_gone(name)
        if unheld:  # whatever moved it there, an operator's answer needs a session to land in
            self._queue(name, lambda: self.holder_ended(name, entered=True))

    def _end_entered(self, name: str, lane: str) -> None:
        """End `name`'s session for its entry into `lane` once, from the lane event or the board's read of the move: an
        end the event queued is lost at a stop, and a board that read the move late (its fold degraded) still ends it."""
        if lane not in self._end_lanes:
            self._entered_end.pop(name, None)
            self._end_retries.pop(name, None)
            self._end_cancelled[name] += 1
        elif self._entered_end.get(name) != lane:
            self._entered_end[name] = lane
            self._end_session(name, lane)

    def _end_closed(self, name: str) -> None:
        """A holder of `name` settled or ended while the task sits in a closed lane: end its session."""
        if lane := derivation.closed_lane(self._port, name, self._end_lanes):
            self._end_session(name, lane)
        else:
            self._end_retries.pop(name, None)
            self._end_cancelled[name] += 1
            self._stop_ends.discard(name)

    def _end_session(self, name: str, lane: str) -> None:
        """Run the end hook, given the lane the task sits in so a reap that cannot read it ends the session all the same."""
        end = self._end
        if end is None:
            return
        cancelled = self._end_cancelled[name]

        def run() -> None:
            with self._lock:
                turn = self._end_turns[name]
            with turn:
                launch()

        def launch() -> None:
            with self._lock:
                self._stop_ends.discard(name)
                if self._end_cancelled[name] != cancelled:
                    return  # the task left its closed lane since this end was queued: its session is not the lane's to end
            at = time.time()  # a settle after the launch is the kept session's next one, which ends it then
            try:
                ended = end(name, lane)
            except Exception:
                logger.exception("task actor: %s's closed-lane end failed", name)
                ended = False
            self._end_again(name, ended)
            if ended:
                logger.info("task actor: %s's closed-lane end launched from %s", name, lane)
                self._end_launched(name, at)

        self._queue(name, lambda: self._ends.put(run))  # in the task's hook order, then off the hook threads

    def _run_ends(self) -> None:
        while (run := self._ends.get()) is not None:
            run()

    def _end_again(self, name: str, ended: bool) -> None:
        """Arm the rerun of a failed end on `END_RETRY_S`, while it has a step left; an end that succeeded clears it. The
        rerun ends the session only while the task still sits in a closed lane."""
        with self._lock:
            if ended:
                self._end_retries.pop(name, None)
                return
            tries = self._end_retries.get(name, 0)
            if tries >= len(END_RETRY_S):
                logger.warning(
                    "task actor: %s's closed-lane end failed %d times; its next settle runs it", name, tries + 1
                )
                self._end_retries.pop(name, None)
                return
            self._end_retries[name] = tries + 1
        self._deadlines.arm(_REAP + name, self._wall() + END_RETRY_S[tries])

    def _end_launched(self, name: str, at: float) -> None:
        """Keep `at` as `name`'s last end launch, dropping the marks of tasks `closed` no longer names."""
        keep = {*self.closed(), name}
        try:  # kept before it shows, so a mark `answered_since` reads survives a restart
            if self._log is not None:
                self._log.put_state_entry(_ENDED, name, at)
                self._log.drop_state_entries(_ENDED, keep)
        except Exception:
            logger.warning("task actor: %s's end launch was not kept", name, exc_info=True)
        with self._lock:
            self._ended = {task: when for task, when in self._ended.items() if task in keep} | {name: at}

    def holder_entered(self, name: str) -> None:
        """A task moved from a parked lane to In Progress settles like an idle holder, except after the operator's answer:
        its claim told the holder through the task topic, and a resume on top costs the answering session a turn."""
        with self._lock:
            agent = self._feed.task(name, lean=True)
            answer = derivation.answer_key(agent) if agent else None
            spent = answer is not None and self._memory.of(name).get("spent_answer") == answer
        if not spent:
            self.holder_settled(name)

    def rebooted(self, name: str, boot: float) -> None:
        """`name` lost its session to the host boot at `boot`, no fault of the task's: its one resume is whole again, once
        for each boot."""
        with self._lock:
            if float(self._memory.of(name).get("rebooted") or 0) < boot:
                self._memory.keep(name, resumed=None, resumes=None, resume_sent=None, rebooted=self._wall())

    def holder_ended(
        self, name: str, wait_ended: bool = False, unreachable: bool = False, entered: bool = False
    ) -> None:
        """A task has no live session. A task in Needs attention, whose session the operator's answer waits on, or in
        Review, whose session review-fix keeps, is resumed once whatever work is left, and stays there, a failed resume
        included. A holder whose task still has work (an open
        criterion, or a pull request of its own not yet ended) is resumed once by the actor's `resume` verdict,
        the session-start service's one start (a transcript to reopen is resumed, none starts fresh), which moves the
        claim to the session; the task stays In Progress. The next loss with no progress (a criterion checked, a phase or
        head change) moves the task to Needs attention with its session kept, as does a resume that fails, naming why.
        A task sent back to In Progress after its own pull requests all ended, none proving work since its work floor,
        is resumed the same way: no lifecycle rule takes it, and its session is revived, never left ended. So is a task
        whose release hook a stop dropped, whatever work is left.
        An awaited event holds the resume until it ends. A task with no work left is the settle's (`holder_settled`),
        and a held resume whose holder is at work again by the time the wait ends is dropped. A nudge that reached no
        session (`unreachable`) resumes a task with no work left too: the settle has no one to nudge, and no later event
        comes. An end heard before any session started since the task's resume is the end that resume answered, replayed
        by each worker start's catch-up or sent twice by the harness: it is dropped, never counted as a second loss.
        The stop of a restart is dropped the same way (`session_ended`), as is a nudge that reaches no session before the
        restarted one starts.
        Any other `unreachable` nudge after the one resume parks the task on the fault, never drops it.
        A task that enters Needs attention with no holder (`lane_entered`) is resumed whatever its count or an earlier
        resume's start not yet heard: the move is a new loss of the holder, which neither answered."""
        with self._lock:
            agent = self._feed.task(name, lean=True)
            unreachable = unreachable or self._memory.has(name, "unreachable")  # a deferred resume keeps its reasons
            entered = entered or self._memory.has(name, "entered")
            self._memory.keep(name, resume_held=None, unreachable=None, entered=None)
            roles = self._feed.roles
            parked = agent is not None and agent["state"] == roles.attention
            operators = parked or (agent is not None and agent["state"] == roles.review)  # a lane the operator works
            if agent is None or not (operators or agent["state"] == roles.working):
                self._end_closed(name)
                self._memory.keep(name, release_due=None, revive=None)
                self._stop_unpicked(name)
                return
            if self._idle is None or agent.get("frozen"):
                self._stop_waiting(name)
                return
            holder = str((self._read(name) or {}).get("assignee") or "")
            unheard = holder and not self._memory.has(name, "restarting")  # no stop of a restart was heard yet
            if unheard and (checkpoint := self._restart_checkpoint(name, agent)):
                self._restart_began(name, holder, checkpoint)  # bounded: a client may never stop the session
            if self._memory.has(name, "restarting"):
                return  # the restart's client resumes it, and `_restart_unstarted` takes one that never does
            if wait_ended and name in self._awake:
                return
            if parked and self.touch([TaskTouched(name, Trigger.ON_IDLE, "session ended")]):
                return  # the ended holder leaves a lifecycle rule to take the task: nothing to resume
            if parked and (self._feed.task(name, lean=True) or {}).get("frozen"):
                return  # `touch` applied a freeze without moving the task
            reentered = parked and entered
            if not operators and isinstance(self._memory.of(name).get("resumed"), str):
                # a lane's mark, "operator" or an older "review"; the working lane's is True
                self._memory.keep(name, resumed=None)
            owed = not operators and self._memory.has(name, "release_due")
            if owed:  # its start is owed whatever resumed predates it; this resume is that start, sent once
                self._memory.keep(name, release_due=None, resumed=None)
            if parked and not reentered:  # the operator's answer needs a session: each end of one is a loss to resume
                if not self._port.holder_gone(name):
                    return  # an earlier session's end heard again: another holds the task
                if self._wall() < float(self._memory.of(name).get("resume_sent") or 0) + _START_BOUND_S:
                    self._retry_later(name, lambda: self.holder_ended(name, unreachable=unreachable))
                    return  # a resume sent not a start bound ago may yet start; none sends more often than that
            elif self._memory.has(name, "resumed") and not reentered:
                if unreachable and not operators:
                    logger.warning("task actor: %s holder unreachable after its one resume", name)
                    self._attend(name, "its holder is unreachable after its one resume", "has no holder route")
                else:
                    logger.info("task actor: %s has no live session and its resume is already sent", name)
                return
            items = agent.get("criteria", ())
            opened = open_criteria(items)
            if not operators:
                if not owed:  # a release owes its session whatever work is left
                    if not agent["prs"] and not opened and not unreachable:
                        return
                    if agent["prs"] and self._ended_unproved(agent) is False:
                        return  # a lifecycle rule takes it, or a merge GitHub has not timed settles on its next read
                if awaited := self._awaits(agent):
                    logger.info("task actor: %s has no live session and its resume waits for an awaited event", name)
                    unreached = True if unreachable else None
                    self._memory.keep(name, awaited=awaited, resume_held=True, unreachable=unreached)
                    self._arm_run_end(name)
                    return
            lane = (
                self._feed.roles.attention if parked else self._feed.roles.review
            )  # each of the operator's lanes counts its one resume apart
            key = (
                (lane, self._progress(agent))
                if operators
                else (tuple(resolved(item) for item in items), self._progress(agent))
                if opened
                else self._progress(agent)
            )
            _, count = self._memory.resumes(name, key)
            if count >= _ONE_TRY and not (reentered or parked):
                if operators:
                    return
                self._memory.keep(name, resumes=None)
                self._attend(name, "its session ended again after its one resume with no progress", "keeps ending")
                return
        verb = "revive" if self._memory.has(name, "revive") else "resume"
        if not self._room(name, verb, slot=not operators):  # no task in the operator's lanes takes a slot
            logger.info("task actor: %s has no live session and its resume waits for room", name)
            with (
                self._lock
            ):  # held: a reconciler reading the task row leaves it to the actor rather than starting a session past it
                self._memory.keep(
                    name,
                    resume_held=True,
                    unreachable=True if unreachable else None,
                    entered=True if entered else None,
                    **({"release_due": True} if owed else {}),  # still owed: the send at room asks again
                )
            return
        with self._lock:
            flag = _OPERATOR_RESUME if operators and not parked else True
            self._memory.keep(name, resumed=flag)  # before the start, so a start heard during the hook's wait clears it
            if parked:
                self._memory.keep(name, resume_sent=self._wall())
        if self._resume(name, lambda: self.holder_ended(name, unreachable=unreachable, entered=entered)):
            with self._lock:
                self._memory.count(name, key, count + 1)
                self._memory.keep(name, revive=None)

    def _restart_checkpoint(self, name: str, agent: dict[str, Any]) -> str | None:
        """The restart checkpoint when the end heard is the stop of that restart: the task's latest comment, not yet spent
        on an earlier stop. The client resumes the same session itself, so the end is no loss of the holder."""
        latest = (self._comments(agent) or [""])[-1]
        spent = self._memory.of(name).get("restart_spent")
        return latest if latest.startswith(RESTART_CHECKPOINT) and latest != spent else None

    def _under_restart(self, name: str, agent: dict[str, Any]) -> bool:
        """Whether a client is stopping and resuming the task's holder: its checkpoint is posted and no stop heard yet,
        or its stop is heard and no session started. The actor then starts no session of its own."""
        return self._memory.has(name, "restarting") or self._restart_checkpoint(name, agent) is not None

    def _resume(self, name: str, again: Callable[[], None], before: str = "") -> bool | None:
        """Run the actor's `resume`, the session-start service's one start, and arm the bound on its start. A resume
        the board or the session-start service did not answer (`transient`) parks nothing: `again` runs once the start
        bound has passed, unless a session started meanwhile; None then. One refused because another session holds the
        task parks nothing; False then. Any other failure parks a task still In Progress (`_park_start`) naming why
        after `before`; False then."""
        try:
            self._idle(name, "resume")
        except Exception as error:
            if start_requests.held_elsewhere(str(error)):
                logger.info("task actor: %s is not resumed, another session runs it: %s", name, error)
                with self._lock:
                    self._memory.keep(name, resumed=None)  # no resume of this actor's: the holder's end is a new loss
                return False
            if start_requests.transient(str(error)):
                logger.warning("task actor: %s has no live session and its resume is tried again: %s", name, error)
                with self._lock:
                    self._memory.keep(name, resumed=None)
                self._retry_later(name, again)
                return None
            logger.warning("task actor: %s has no live session and could not be resumed: %s", name, error)
            with self._lock:
                now = self._feed.task(name, lean=True)
                if now and now["state"] == self._feed.roles.working:  # a parked task is already with the operator
                    # no session started, so a later return to In Progress resumes it
                    self._memory.keep(name, resumed=None)
                    self._park_start(
                        name,
                        f"{before}no session can start for it: {error}",
                        "could not be resumed",
                        ("Start one by hand or rescope?", ("start a session on it by hand", "rescope the task")),
                        getattr(error, "board_fault", False),
                    )
            return False
        self._deadlines.arm(_STARTED + name, self._wall() + _START_BOUND_S)
        return True

    def _restarted(self, name: str, agent: dict[str, Any], before: str) -> bool:
        """Whether the board's one restart of a dispatch that never started is spent at `agent`'s progress and criteria, so
        the caller moves the task to Needs attention. Otherwise, or while a restart still waits for room, the restart is
        kept for the caller to send once it releases the lock (`_send_restart`): a `resume` once Sessions has room,
        whose park on a failure names why after `before`."""
        memory = self._memory.of(name)
        key = digest((self._progress(agent), tuple(resolved(item) for item in agent.get("criteria", ()))))
        if memory.get("restart") is None and memory.get("restarted") == key:
            self._memory.keep(name, restarted=None)
            return True
        self._memory.keep(name, restarted=key, restart=memory.get("restart") or before)
        return False

    def _send_restart(self, name: str) -> None:
        with self._lock:
            before = self._memory.of(name).get("restart")
            now = self._feed.task(name, lean=True)
        if before is None or now is None or now["state"] != self._feed.roles.working or now.get("frozen"):
            self._stop_waiting(name)  # sent already, or the task left In Progress or was frozen while it waited
            with self._lock:
                self._memory.keep(name, restart=None)
            return
        if not self._room(name, "restart"):
            logger.info("task actor: %s's restart waits for room", name)
            return
        with self._lock:
            self._memory.keep(name, restart=None)
        if self._resume(name, lambda: self._restart_again(name, before), before) is False:
            # parked: a return to In Progress starts its nudges and restart afresh
            with self._lock:
                self._memory.keep(name, resumes=None, restarted=None)

    def _restart_again(self, name: str, before: str) -> None:
        with self._lock:
            self._memory.keep(name, restart=before)
        self._send_restart(name)

    def dispatched(self, name: str, session: str, rebind: bool = False) -> None:
        """A session was dispatched to `name`: pin it as the task's holder, and move a Ready task, or a Needs attention one
        the operator answered, to In Progress, whoever relayed the answer: it takes no session slot, so the cap never holds
        it. An unanswered Needs attention task its holder is dispatched to again stays parked; one no session holds moves,
        that dispatch being a fresh start. A `rebind` (a parked session resumed under a new id) pins it and leaves a Needs attention or Review task where it is.
        A task another live session holds keeps that holder; an ended one (`session_ended` keeps it) gives way. An answered task's move wakes the holder with `HOLDER_RESUME`: the move reads as the holder's
        own, which its bridge quiets, and the answering command found the task still in Needs attention."""
        self._pin(name, session, rebind)

    def _pin(self, name: str, session: str, rebind: bool) -> str | None:
        # why the dispatch left the session without the task, else None
        with self._lock:
            agent = self._feed.task(name, lean=True)
            roles = self._feed.roles
            if (
                agent is None
                or not session
                or agent["state"] not in (roles.ready, roles.attention, roles.working, roles.review)
            ):
                why = "no session" if not session else "no feed row" if agent is None else f"state {agent['state']}"
                logger.info("task actor: a dispatch of %r to %s was not acted on: %s", session, name, why)
                return f"{name}: the dispatch was not acted on: {why}"
            if agent["state"] == roles.review and not rebind:
                return f"{name} is in {roles.review}: only a resume is dispatched to it"
            holder = str((self._read(name) or {}).get("assignee") or "")
            if holder and holder != session and self._session_gone(holder):
                # an ended holder keeps the task until a session takes it: this one does, though `same_session` reads
                # two sessions named for one task as one
                holder = ""
            if holder and not same_session(holder, session):
                logger.info(
                    "task actor: %s stays with %s, which a dispatch of %s did not displace", name, holder, session
                )
                return f"{name} is held by {holder}"
            parked = agent["state"] == roles.attention
            rebound = rebind and agent["state"] in (
                roles.attention,
                roles.review,
            )  # its session runs on under a new id: the task stays where it is, no start to bound
            answered = False
            if parked and not rebound:
                key = derivation.answer_key(agent)
                answered = key is not None and not same_session(session, derivation.answer_session(agent))
                if not answered and _unstarted_why(session) in derivation.question(agent):
                    logger.info(
                        "task actor: a dispatch of %s to %s was not acted on: the replay of the dispatch it is parked for"
                        " (holder %s)",
                        session,
                        name,
                        holder or "none",
                    )
                    # the replay of the dispatch the task is parked for, which never started; an answer ends it
                    return f"{name} is parked for this session's unstarted dispatch until the operator answers"
                if holder and key is None:
                    logger.info(
                        "task actor: %s stays parked on its unanswered ask, dispatched again to %s", name, session
                    )
                    self._hold(name, session)
                    return None
            if not rebound:
                self._deadlines.arm(_STARTED + name, self._wall() + _START_BOUND_S)
            moving = agent["state"] != roles.working and not rebound
            if holder and not moving:
                self._hold(name, session)  # a holder from before the link store: the dispatch adopts it
                return None
            changes = {"status": roles.working, "assignee": session} if moving else {"assignee": session}
            comment = f"{derivation.DISPATCHED_NOTE} {session} holds it."
            refusal = self._judged(name, changes, comment) if moving else Written(True, name)
            self._dispatching[name] = session
            written = (
                refusal
                if not refusal.ok
                else self._apply(
                    name, changes, comment, again=lambda: self._redispatch(name, session, rebind), session=session
                )
            )
            if not (written.transient and name in self._lock_tries):
                self._dispatching.pop(name, None)
        if not written.ok:
            logger.warning("task actor: a dispatch of %s to %s was not pinned: %s", session, name, written.output)
            return (
                f"{written.output}; the actor retries the hold: run start again"
                if written.transient
                else written.output
            )
        self._hold(name, session)
        self._park_on_covering(name)
        if answered:
            self._wake_answered(name)
        return None

    def _wake_answered(self, name: str) -> None:
        at = datetime.fromtimestamp(self._wall(), _FREEZE_ZONE).strftime("%H:%M:%S")  # tells two answers' wakes apart
        if not self._wake_holder(
            name,
            HOLDER_RESUME,
            f"Operator answer recorded at {at}: read it with `board_query` of {name} (`readable`) and act on it",
        ):
            logger.warning("task actor: the log refused the answer wake of %s: its holder was not told", name)
            self._retry_later(name, lambda: self._wake_answered(name))  # until the log takes it, never again after

    def _follow_answer(self, name: str, section: str) -> None:
        """Tell an answered task's holder of the answer its `section` carries: a live one, or one whose liveness cannot be
        read, is woken, and a task whose holder ended gets a session through start unless an open incident covers it, the
        answer being progress no earlier resume answered. One citing the holder's own session tells nobody."""
        with self._lock:
            blocked = self._park_on_covering(name) or bool(self._covering_blockers(name))  # parked now, or already
        with self._lock:
            agent = self._feed.task(name, lean=True)
        if agent and same_session(self._holder(name), derivation.answer_session(agent)):
            return
        if self._idle is None or self._port.alive(name) is not False:
            self._wake_answered(name)
            return
        if blocked:
            return
        with self._lock:  # a `revive` waits for room across the record change telling of the move
            self._memory.keep(name, resumed=None, resumes=None, revive=True, resume_held=True, unreachable=True)
        self.holder_ended(name, unreachable=True)

    def _holder(self, name: str) -> str:
        holder = str((self._read(name) or {}).get("assignee") or "")
        return "" if holder == "released" else holder

    def _covering_blockers(self, name: str) -> list[str]:
        """The owner of each open incident covering `name` that its holder did not find, which blocks its start."""
        holder = self._holder(name)
        return [
            owner
            for owner in self.covering(name)
            if not any(same_session(holder, each) for each in finders_of(self._memory.of(owner)[INCIDENT_LABEL]))
        ]

    def _park_on_covering(self, name: str) -> bool:
        """Park a claimed or releasing task on the owner of each open incident whose scope covers it, so it never starts
        into the fault; whether it must not start now."""
        with self._lock:
            agent = self._feed.task(name, lean=True)
            if agent is None or agent["state"] not in (self._feed.roles.working, self._feed.roles.waiting):
                return False
            waits = list(agent.get("dependencies", ()))
            owners = [owner for owner in self._covering_blockers(name) if owner not in waits]
            if not owners:
                return False
            sources = {owner: self._memory.of(owner)[INCIDENT_LABEL]["source"] for owner in owners}
            written = self._apply(
                name,
                incident_park.changes(waits, self._dependency_kinds(name), sources),
                "Waiting on "
                + ", ".join(f"{owner}: {source} reaches this task" for owner, source in sources.items())
                + "; released when each is Done.",
            )
            if written.ok:
                for owner in owners:
                    self._record_parked(owner, [name])
            self._unsettled = (
                self._unsettled or written.transient
            )  # a locked board: the next pass judges the start anew
            return written.ok or written.transient

    def _dependency_kinds(self, name: str) -> Mapping[str, Any]:
        return (self._read(name) or {}).get("dependencyKinds") or {}

    def _record_parked(self, owner: str, names: Iterable[str]) -> None:
        # under the lock: a memory write replaces the task's whole record
        if incident := self._memory.of(owner).get(INCIDENT_LABEL):
            self._memory.keep(owner, **{INCIDENT_LABEL: incident_park.with_parked(incident, list(names))})

    def _redispatch(self, name: str, session: str, rebind: bool) -> None:
        """The retry of a dispatch whose write the board refused as locked: it runs again from the task and session as they
        stand, and not at all once the session ended."""
        with self._lock:
            if self._dispatching.get(name) == session:
                self.dispatched(name, session, rebind)

    def gone_holder(self, name: str) -> str:
        """The session `name`'s assignee names when its process no longer runs, else empty (a person's name included): `follow_holder_idle` ends it at
        the start, as no exit watch saw a holder that died while the actor was down."""
        holder = str((self._read(name) or {}).get("assignee") or "")
        return holder if holder and self._session_gone(holder) else ""

    def session_ended(self, name: str, session: str) -> None:
        """The harness ended `session`: the task keeps its lane, since started work never returns to Ready, and keeps its
        holder too, which names the thread a resume reopens; only the reap of a task in a closed lane (`end_lanes`)
        clears it. The stop of a restart (`_restart_checkpoint`) keeps the lease and starts nothing: the client
        resumes the same session itself, so its end, sent twice included, is dropped until that session starts, and the
        session has its one resume anew. One not started within the start bound loses the lease (`_restart_unstarted`)."""

        with self._lock:
            if self._dispatching.get(name) == session:
                del self._dispatching[name]
            holder = str((self._read(name) or {}).get("assignee") or "")
            if not same_session(holder, session):
                return
            if self._memory.has(name, "restarting"):  # the restart's end, sent again
                return
            agent = self._feed.task(name, lean=True)
            if agent is not None and (checkpoint := self._restart_checkpoint(name, agent)):
                self._restart_began(name, session, checkpoint)
                return
            if derivation.closed_lane(self._port, name, self._end_lanes) is None:
                written = Written(True, name)  # a hibernated or lost session's task still names it
            else:
                written = self._apply(name, {"assignee": ""}, "", again=lambda: self.session_ended(name, session))
        if written.ok:
            self._hold(name, None)
        else:
            logger.warning("task actor: the lease of %s on %s was not ended: %s", session, name, written.output)

    def _restart_began(self, name: str, session: str, checkpoint: str) -> None:
        """Keep the restart of `session`: it has its one resume anew, and one not started within the start bound is
        lost."""
        self._memory.keep(name, resumes=None, resumed=True, restarting=session, restart_spent=checkpoint)
        self._deadlines.arm(_RESTARTED + name, self._wall() + _START_BOUND_S)

    def _restart_unstarted(self, name: str) -> None:
        """The start bound on a restart fell with no `SESSION_STARTED` heard: its session, unless seen live, is lost."""
        with self._lock:
            session = self._memory.of(name).get("restarting")
            if not session:
                return
            self._memory.keep(name, restarting=None, resumed=None)
            if self._session_live(name):
                return
            self.session_ended(name, str(session))  # under the lock: a session starting between would lose its lease
            self.holder_ended(name, unreachable=True)  # resumed with no open work too: no nudge is left to do it

    def link_requested(self, ask: Mapping[str, Any]) -> None:
        """A session's `deliver` asked for a link (a `link-requested` entry's fields): write it only when the session named
        holds the task named, and publish `link-written`, or `link-refused` with its reason and no link, on the task's topic
        (`task.<uuid>.link-written`), naming the ask's `request`. Nothing is answered without a log or a writer."""
        self._publish_answer(ask, self._answer_link, link_events.MACHINE)

    def start_requested(self, ask: Mapping[str, Any]) -> None:
        """A hand-started session's `agent-cmd start` sent a start intent (a `start-requested` entry's fields): adopt the
        session as the task's holder by the dispatch it publishes, once the harness confirms it live, and publish
        `start-adopted`, or `start-refused` with its reason and no holder, on the task's topic, naming the ask's `request`.
        A task a live session holds refuses it; the holder's session end frees it for the intent sent again."""
        if answer := self._answer_start:
            self._publish_answer(ask, partial(self._pinned_start, answer), start_intents.MACHINE)

    def _pinned_start(
        self, answer: Callable[[Mapping[str, Any]], tuple[str, str, dict[str, Any]]], ask: Mapping[str, Any]
    ) -> tuple[str, str, dict[str, Any]]:
        # the dispatch's follower pins too late for the answer, and a write it refuses would read as adopted
        event, task, data = answer(ask)
        if event == start_intents.ADOPTED and (why := self._pin(task, data["session"], rebind=False)):
            return start_intents.REFUSED, task, {**data, "error": why}
        return event, task, data

    def _publish_answer(
        self,
        ask: Mapping[str, Any],
        answer: Callable[[Mapping[str, Any]], tuple[str, str, dict[str, Any]]] | None,
        machine: str,
    ) -> None:
        if answer is None or self._log is None:
            return
        event, task, data = answer(ask)
        event_id = f"{ask.get('source')}/{event}/{ask['request']}"
        fields = machine_events.fields_of(machine, event, actor=ACTOR, task=task, event_id=event_id, data=data)
        if self._log.publish(machine_events.STREAM, fields) is None:
            logger.warning("task actor: the log refused the %s of ask %s", event, ask["request"])
            return
        try:  # the asker waits seconds for it, and the bridge, behind every other event, publishes it later
            self._answered(event_id, fields)
        except Exception:
            logger.warning(
                "task actor: %s of ask %s was not sent ahead of the bridge", event, ask["request"], exc_info=True
            )

    def incidents_requested(self) -> None:
        """Make each incident open an agent asked for, then take the request back: the actor records the incident on its
        owner task, parks on that owner the Ready, Waiting and held working tasks its scope covers, and publishes it. A
        second open of an incident an open owner already records joins that owner, parking only a task not yet waiting
        on it."""
        if self._log is None:
            return
        for source, row in incident_requests.requested(self._log).items():
            if self._open_incident(source, row):  # a locked board keeps the request, which its own retry makes again
                incident_requests.withdraw(self._log, source, row["at"])

    def covering(self, name: str) -> list[str]:
        """The owner of each open incident whose scope selects `name`, whatever its lane: none covers its own owner or a
        task an owner depends on, directly or through another dependency, an incident narrowed to failing pull requests covers none, and an owner's Done closes
        its incident."""
        agent = self._feed.task(name, lean=True)
        if agent is None:
            return []
        return [
            owner["id"]
            for owner, scope in self._open_incidents()
            if holds(owner, scope, agent, self._dependency_closure(owner["id"]))
        ]

    def _dependency_closure(self, owner: str) -> set[str]:
        return dependency_closure(owner, lambda name: (self._feed.task(name, lean=True) or {}).get("dependencies", ()))

    def _open_incidents(self) -> Iterator[tuple[dict[str, Any], dict[str, Any]]]:
        """Each open task recording an incident, with the incident's scope."""
        for owner in self._feed.open_tasks():
            if scope := self._incident_scope(owner):
                yield owner, scope

    def _incident_scope(self, owner: Mapping[str, Any] | None) -> dict[str, Any] | None:
        # the scope of the incident the open task `owner` records, until it is Done
        if owner is None or INCIDENT_LABEL not in owner.get("labels", ()) or owner["state"] == self._feed.roles.done:
            return None
        return self._memory.of(owner["id"]).get(INCIDENT_LABEL)

    def _incident_owner(self, source: str, row: Mapping[str, Any]) -> str | None:
        """The open task the incident `source` waits on: the owner an open incident records, else the `--owner` task the
        request names, else the one this actor filed that the feed has not yet reported, else a new one."""
        done = self._feed.roles.done
        if recorded := next((each["id"] for each, kept in self._open_incidents() if kept["source"] == source), None):
            self._made.pop(source, None)
            return recorded
        if given := row.get("owner"):
            agent = self._feed.task(given, lean=True)
            return given if agent is not None and agent["state"] != done else None
        made = self._made.get(source)
        if made and (kept := self._read(made)) is not None and kept.get("status") != done:
            return made
        if self._create is not None and (owner := self._create(f"Incident {row['type']} {row['key']}", source)):
            self._made[source] = owner
            return owner
        return None

    def _open_incident(self, source: str, row: Mapping[str, Any]) -> bool:
        """Make the open `row` asks for; False while a locked board left a task unparked, so the request must stay."""
        failing = bool(row.get("failingPull"))
        # the scope the open passed (`--kinds`/`--areas`) replaces the type's
        reach = chosen(row.get("kinds"), row.get("areas"), self._incidents.get(row["type"]))
        if reach is None:
            logger.warning("task actor: the incident %s selects no kind or area, so it was not opened", source)
            return True
        with self._lock:
            owner = self._incident_owner(source, row)
            if owner is None:
                logger.warning("task actor: the incident %s has no open owner task and none was filed", source)
                return True
            agent = self._feed.task(owner, lean=True) or {
                "labels": [INCIDENT_LABEL]
            }  # a filed owner is not in the feed yet
            scope = {
                "source": source,
                "finder": row["finder"],
                "at": row["at"],
                "kinds": list(reach.kinds),
                "areas": list(reach.areas),
                **({"failingPull": True} if failing else {}),
            }
            recorded = self._memory.of(owner).get(INCIDENT_LABEL)
            if (
                recorded and recorded["source"] != source
            ):  # one owner holds one incident: another's scope must not stand for it
                logger.warning(
                    "task actor: the incident %s names %s, which already records %s, so it was not opened",
                    source,
                    owner,
                    recorded["source"],
                )
                return True
            kept = recorded or scope
            # a session that joins works the fault too; `finders_of` reads a row asked before rows listed `finders`
            if joined := [each for each in finders_of(row) if each not in finders_of(kept)]:
                kept = {**kept, "finders": [*finders_of(kept), *joined]}
            self._memory.keep(owner, **{INCIDENT_LABEL: kept})
            if cites := row.get("cites"):
                self._cite_owner(owner, cites)
            if INCIDENT_LABEL not in agent.get("labels", ()):  # the label is what the covering read selects owners by
                self._apply(owner, {"labels": [*agent.get("labels", ()), INCIDENT_LABEL]}, "")
            finders = set(finders_of(kept))
            stored = Reach(tuple(kept["kinds"]), tuple(kept["areas"]))  # a join keeps the scope the first open recorded
            parked, locked = self._park_on_incident(owner, source, stored, finders, failing)
        # a join publishes only when it parked a task, and then names those holders alone, unless no publish of the
        # incident has gone out yet
        if (
            self._publish is None
            or row["type"] == incident_requests.BOARD_DOWN
            or (kept.get("published") and not parked)
        ):
            return not locked
        body: dict[str, Any] = {
            "type": row["type"],
            "key": row["key"],
            "finder": row["finder"],
            "task": owner,
            "at": int(row["at"]),
            **(
                {"parked": [token(holder) for holder in parked.values() if holder]}
                if failing or kept.get("published")
                else {}
            ),
        }
        try:
            self._publish(source, json.dumps(body).encode())
        except Exception:  # the next open of the incident publishes it again
            logger.exception("task actor: the incident %s was not published", source)
            return not locked
        if not kept.get("published"):
            with self._lock:  # the park above added to the record `kept` was read from
                recorded = self._memory.of(owner).get(INCIDENT_LABEL) or kept
                self._memory.keep(owner, **{INCIDENT_LABEL: {**recorded, "published": True}})
        return not locked

    def _cite_owner(self, owner: str, refs: Sequence[str]) -> None:
        # the UUID comes from the board's record: an owner just filed is not in the feed yet
        if uuid := str((self._read(owner) or {}).get("uuid") or ""):
            self._cite(owner, uuid, refs)
        else:
            logger.warning("task actor: %s has no uuid, so its incident's refs %s were not linked", owner, refs)

    def _park_on_incident(
        self, owner: str, source: str, reach: Reach, finders: set[str], failing: bool
    ) -> tuple[dict[str, str], bool]:
        """Park on `owner` each Ready task, Waiting task, held working task and idle-escalated one `reach` selects that does
        not wait on it yet: never the owner, a task it depends on directly or transitively, or, unless `failing`, a task a session that opened
        the incident holds. With `failing`, only a task whose own open pull request's checks read failing.
        Answers each parked task's holder, empty for one nobody holds, and whether a locked board left one unparked: its
        retry opens the incident again."""
        exempt = {owner, *self._dependency_closure(owner)}
        comment = f"Waiting on {owner}: {source} reaches this task; it is released when {owner} is Done."
        parked: dict[str, str] = {}
        locked = False
        lanes = (self._feed.roles.ready, self._feed.roles.waiting, self._feed.roles.working)
        for agent in self._feed.open_tasks():
            name, waits = agent["id"], list(agent.get("dependencies", ()))
            parkable = agent["state"] in lanes or (
                agent["state"] == self._feed.roles.attention and derivation.idle_escalated(agent)
            )
            if name in exempt or owner in waits or not parkable or not reach.selects(agent):
                continue
            holder = self._holder(name)
            if agent["state"] == self._feed.roles.working and not holder:
                continue
            # a finder's task is spared unless `failing`: its own failing pull request is what it found
            if not failing and any(same_session(holder, finder) for finder in finders):
                continue
            if failing and derivation.pr_checks_failed(self._port, self._feed.task(name, lean=True) or agent) is None:
                continue
            changes = incident_park.changes(waits, self._dependency_kinds(name), {owner: source})
            written = self._apply(name, changes, comment, again=self.incidents_requested)
            if written.ok:
                parked[name] = holder
            locked = locked or written.transient
        if parked:
            self._record_parked(owner, parked)
        return parked, locked

    def start_failed(self, only: str = "") -> None:
        """A Ready task, an In Progress one the operator started, or a Review one a policy's session start failed for, could not
        be started: park it with the reason (`_park_start`), then take the failure back. A task that left those lanes
        meanwhile keeps its lane. A retry after a locked board names its `only` task, so a
        lock that persists never multiplies the scan's timers."""
        if self._log is None:
            return
        faults = start_requests.board_faults(self._log)
        for name, reason in start_requests.failed(self._log).items():
            if only and name != only:
                continue
            with self._lock:
                agent = self._feed.task(name, lean=True)
                roles = self._feed.roles
                if (
                    agent is not None
                    and agent["state"] in (roles.ready, roles.working, roles.review)
                    and not start_requests.held_elsewhere(reason)  # the task runs: nothing to park
                    and not self._park_start(
                        name,
                        reason,
                        "could not be started",
                        ("Start a session on it?", ("start it by hand", "rescope the task")),
                        name in faults,
                        again=lambda name=name: self.start_failed(name),
                    )
                ):
                    # the backoffs ran out with no timer armed: a lock that long retries
                    if name not in self._lock_tries:
                        self._retry_after(max(LOCK_BACKOFF_S, default=0.0), self.start_failed, name)
                    continue  # the failure stays until the retry parks the task
            start_requests.forgive(self._log, name)

    def _room(self, name: str, verb: str, slot: bool = True, keep: bool = False, reserve: bool = False) -> bool:
        """Whether Sessions has room for the process `name`'s `verb` start runs; `slot` is whether it counts against the
        session cap. A refused one waits, and `capacity_changed` sends it once room frees. `reserve` holds an admitted
        one's slot until the board counts it, so the next check does not admit another into the same slot."""
        try:
            admitted = (
                self._capacity is None or self._log is None or self._capacity.admit(name, verb, slot, keep, reserve)
            )
        except Exception as error:
            if "database is locked" not in str(error):
                raise
            # a busy store is no fault of the task: raised, it would park the task
            logger.warning("task actor: %s's %s start is tried again: %s", name, verb, error)
            self._blocked.add(name)
            self._retry_after(max(LOCK_BACKOFF_S, default=0.0), self._queue, name, lambda: self._send(name, verb))
            return False
        if admitted:
            self._blocked.discard(name)
            with self._lock:  # a memory write replaces the task's whole record
                self._memory.keep(name, slot_wanted=None)
            return True
        self._blocked.add(name)
        self._await_headroom(start_requests.waiting(self._log)[name]["dimension"])
        # the card draws "waiting for room" from its own read; a working holder waits for none. A session that ended
        # with a tool use its last event heard leaves the name in `_awake`, so an ended placement overrules it.
        placed = self._feed.machine_task(HARNESS_MACHINE, name)
        working = name in self._awake and not (placed and placed["state"] == "ended")
        with self._lock:
            self._memory.keep(name, slot_wanted=None if working else True)
        return False

    def _await_headroom(self, dimension: str) -> None:
        """No event says CPU or memory freed, so a start refused for either is tried again once the start bound passes."""
        if dimension in HEADROOM and not self._room_armed:
            self._room_armed = True
            self._deadlines.arm(_ROOM, self._wall() + _START_BOUND_S)

    def _unreserve(self, name: str) -> None:
        self._admitted.discard(name)
        if self._capacity is not None:
            self._capacity.release(name)

    def _stop_waiting(self, name: str, seen: str | None = "") -> None:
        if self._capacity is None:
            return
        try:
            self._capacity.withdraw(name, seen)
            with self._lock:  # a memory write replaces the task's whole record
                self._memory.keep(name, slot_wanted=None)
        except Exception as error:  # the next change of room finds the start no longer needed and takes it back
            logger.warning("task actor: the waiting start of %s was not withdrawn: %s", name, error)

    def _picked_in(self, name: str, lane: str) -> bool:
        row = None if self._log is None else start_requests.waiting(self._log).get(name)
        return (
            row is not None
            and row["verb"] == _PICK
            and lane == (self._review if row["prompt"] == "Verify" else self._feed.roles.ready)
        )

    def _stop_unpicked(self, name: str) -> None:
        """Withdraw the start waiting for `name` unless it is the scheduler's pick: a picked task is Ready, so the end or
        settle of its earlier session is no reason to drop the pick (`_send_pick` takes it back when it cannot start)."""
        if self._waiting_verb(name) != _PICK:
            self._stop_waiting(name)

    def _session_live(self, name: str, since: float = 0.0) -> bool:
        """Whether `name`'s session moved after `since` and has not ended."""
        placed = self._feed.machine_task(HARNESS_MACHINE, name)
        return placed is not None and placed["state"] != "ended" and placed["active"] > since

    def _waiting_verb(self, name: str) -> str | None:
        return None if self._log is None else start_requests.waiting(self._log).get(name, {}).get("verb")

    def capacity_changed(self) -> None:
        """Room may have freed: try each waiting start again, the one refused first first."""
        if self._log is None:
            return
        for name, row in sorted(start_requests.waiting(self._log).items(), key=lambda item: item[1]["at"]):
            self._queue(name, lambda name=name, row=row: self._start_waiting(name, row))

    def _start_waiting(self, name: str, row: dict[str, Any]) -> None:
        """Run the path that wanted `name`'s waiting start, which derives again whether it is still needed."""
        if self._capacity is None or self._log is None or start_requests.waiting(self._log).get(name) != row:
            return  # sent, withdrawn or replaced while this call was queued
        if row["verb"] in ("resume", "revive") and self._session_live(name, row["at"]):
            with self._lock:
                self._memory.keep(name, resume_held=None)
            self._stop_waiting(name)  # answered already: a session since
            return
        if row["verb"] in _KEPT and name in self._retrying:
            return  # its retry sends it
        if refused := self._capacity.refused(name, row["slot"]):
            self._await_headroom(refused[0])
            return  # still no room: it keeps its place
        self._blocked.discard(name)
        self._send(name, row["verb"])
        if (
            row["verb"] not in _KEPT
            and name not in self._blocked
            and start_requests.waiting(self._log).get(name) == row
        ):
            self._stop_waiting(name)  # the path sent nothing: the work is gone

    def _send(self, name: str, verb: str) -> None:
        """Run the path that sends `name`'s `verb` start, which derives again whether it is still needed."""
        if verb == "restart":
            self._send_restart(name)
        elif verb == _LAUNCH:
            self._send_launch(name)
        elif verb == _POLICY:
            self._send_policy(name)
        elif verb == _PICK:
            self._send_pick(name)
        elif verb == _LIMIT:
            self._send_limit(name)
        elif self._released_waiting(name):
            with self._lock:
                self.touch([TaskTouched(name, Trigger.ON_IDLE, "room")])  # derives the release again, now admitted
        else:
            self.holder_ended(name)

    def _released_waiting(self, name: str) -> bool:
        """Whether `name` is still in Waiting, its release held for room."""
        with self._lock:
            agent = self._feed.task(name, lean=True)
        return agent is not None and agent["state"] == self._feed.roles.waiting

    def _send_launch(self, name: str) -> None:
        """Start a session on an unheld task the operator moved to In Progress, once Sessions has room for it."""
        if (launch := self._launch) is None:
            return
        with self._lock:
            now = self._feed.task(name, lean=True)
        if now is None or now["state"] != self._feed.roles.working or now.get("frozen") or now["assignee"]:
            self._stop_waiting(name)
            return
        if not self._room(name, _LAUNCH, keep=True):  # waits until sent, so a restart sends it
            return
        if self._attempt(name, lambda: launch(name), lambda: self._send_launch(name)):
            self._stop_waiting(name)

    def policy_moment(self, entry: Entry, ack: Callable[[], None] = lambda: None) -> None:
        """A hook point's event touched a task: carry out the actions of the policy bindings it matches, in the task's
        own turn, then `ack` it. Nothing is read to find it, and one not acked when the actor stops is carried out again
        by the next start."""
        policy = self._policy
        if policy is None or not (moment := policy.resolve(entry)):
            ack()
            return

        def act() -> None:
            try:
                # The task may have moved while this waited its turn or was retried: act on it as it stands now.
                if fresh := policy.resolve(entry):
                    policy.run(entry, fresh, self.policy_start)
            except Exception as error:
                if "database is locked" in str(error):
                    raise  # `queued` runs it again, and the ack waits for that
                logger.exception("task actor: the policy actions of moment %s raised", entry.id)
            ack()  # a moment whose actions raised is acked too, or each start would read it again

        self.queued(moment[0]["id"], act)

    def policy_start(self, name: str, prompt: str, holder: str = "") -> None:
        """A policy's `start_session` for `name`, whose dead `holder` the new session replaces. The ask is kept in the
        task's memory, so a restart sends it, and runs as any start does: it waits for Sessions room."""
        with self._lock:
            self._memory.keep(name, policy_start={"prompt": prompt, "holder": holder})
        self._queue(name, lambda: self._send_policy(name))

    def _send_policy(self, name: str) -> None:
        """Start the session a policy asked for once Sessions has room for it; a task in the operator's lanes takes no slot."""
        if (session_start := self._session_start) is None:
            return
        with self._lock:
            now = self._feed.task(name, lean=True)
            asked = self._memory.of(name).get("policy_start")
        if now is None or not asked or now.get("frozen") or self._alive(name) or self._under_restart(name, now):
            self._policy_done(name)  # the task left, a live session holds it or a restart resumes it: nothing to start
            return
        roles = self._feed.roles
        if not self._room(name, _POLICY, slot=now["state"] not in (roles.attention, roles.review), keep=True):
            return
        if self._attempt(
            name, lambda: session_start(name, asked["prompt"], asked["holder"]), lambda: self._send_policy(name)
        ):
            self._policy_done(name)

    def limit_stopped(self) -> None:
        """A session stopped on its account's usage limit (`usage_limits`): answer each stop once."""
        if self._log is None:
            return
        for name in sorted(usage_limits.stopped(self._log)):
            self._queue(name, lambda name=name: self._send_limit(name))

    def _send_limit(self, name: str) -> None:
        """Answer `name`'s usage-limit stop: while an account has room, one resume, which the session-start service moves
        to that account; with none, the task waits for room (`capacity_changed` sends it again once an account frees or the
        harness is switched, as a start off Claude needs no account),
        commented once, and the pane is never typed into. A resume the service refuses for want of an account keeps
        the stop for its retry; any other end of it, or a task that left In Progress, settles the stop."""
        if self._idle is None or (log := self._log) is None:
            return
        row = usage_limits.stopped(log).get(name)
        with self._lock:
            now = self._feed.task(name, lean=True)
        if row is None:
            self._stop_waiting(name)
            return
        if now is None or now["state"] != self._feed.roles.working or now.get("frozen"):
            self._end_limit(name, log, row)
            return
        waited = name in start_requests.waiting(log)  # a second stop while it waits says nothing new
        wait = f"{name} waits, idle, until a Claude account has room (the stopped one resets {_clock_label(row['until'])}) or the harness is switched."
        if not self._room(name, _LIMIT, slot=False, keep=True):
            if not waited:
                self._apply(name, {}, wait)
            return
        resumed = self._resume(name, lambda: self._send_limit(name))
        if resumed is None:  # refused or unanswered: tried again once the start bound passes
            if not waited:
                self._apply(name, {}, wait)
        else:
            self._end_limit(name, log, row)

    def _end_limit(self, name: str, log: EventLog, row: dict[str, Any]) -> None:
        self._stop_waiting(name)
        usage_limits.settle(log, name, row["at"])

    def _send_pick(self, name: str) -> None:
        """Start the session the scheduler picked `name` for once Sessions has room: the row it left waiting carries the
        prompt. The actor's own read of the task may not show it yet, so the start waits on room alone: the session
        service refuses a task that is not startable."""
        if (session_start := self._session_start) is None or self._log is None:
            return
        row = start_requests.waiting(self._log).get(name)
        if row is None or row["verb"] != _PICK:
            return
        if self._alive(name):
            self._stop_waiting(name)  # a live session holds it: nothing to start
            return
        if not self._room(name, _PICK, keep=True):
            return
        if self._attempt(
            name,
            lambda: session_start(name, row["prompt"], "", row.get("model", ""), row.get("effort", "")),
            lambda: self._send_pick(name),
        ):
            self._stop_waiting(name)

    def _attempt(self, name: str, start: Callable[[], object], again: Callable[[], None]) -> bool:
        """Run `start`; whether it is over: a transient refusal runs `again` once the start bound passes, any other failure is kept for `start_failed` to park."""
        try:
            start()
        except Exception as error:
            if start_requests.transient(str(error)):
                logger.warning("task actor: %s's session start is tried again: %s", name, error)
                self._retry_later(name, again)
                return False
            logger.warning("task actor: no session could be started for %s: %s", name, error)
            if self._log is not None:  # `start_failed` parks it with the reason
                start_requests.fail(self._log, name, str(error), getattr(error, "board_fault", False))
        return True

    def _policy_done(self, name: str) -> None:
        with self._lock:
            self._memory.keep(name, policy_start=None)
        self._stop_waiting(name)

    def _retry_later(self, name: str, again: Callable[[], None]) -> None:
        """Run `again` once the start bound has passed, unless a session starts first."""
        with self._lock:
            self._retrying[name] = again
        self._deadlines.arm(_RETRY + name, self._wall() + _START_BOUND_S)

    def _apply_unseen_merge(self, name: str) -> None:
        """Before the settle that would park `name`, store the merge GitHub reports now for a ready pull request of its
        own, as GitHub can first send the `closed` delivery minutes after the merge. A failed read says nothing."""
        with self._lock:
            agent = self._feed.task(name, lean=True)
            if self._live_pull is None or not agent:
                return
            _, count = self._memory.resumes(name, self._nudge_key(agent))
            if count < _ONE_TRY:
                return
            records = [self._record(url) for url in self._own_prs(agent)]
        for record in records:
            if not record or record["state"] != "OPEN" or record["isDraft"]:
                continue
            repo, number = record["repo"], record["number"]
            try:
                pull = self._live_pull(repo, number)
                if pull.get("merged"):
                    apply_merge(self._store, repo, number, pull, self._wall())
            except Exception as error:
                logger.warning("task actor: cannot read whether %s#%s merged: %s", repo, number, error)

    def _nudge_step(self, name: str, progress: tuple[Any, ...], count: int) -> None:
        if not self._confirmed(name):
            return
        refusal = self._refused.get(name)
        if refusal and count >= _ONE_TRY:
            return  # the holder was told the refusal; the task stays In Progress until a change repairs it
        if count >= _ONE_TRY:
            asking = self._asking(name)
            with self._lock:
                now = self._feed.task(name, lean=True)
                if not now or now["state"] != self._feed.roles.working or asking or name in self._awake:
                    return
                if derivation.unmet(self._port, now):
                    return  # it waits on a dependency, whose finish is its next event
                self._memory.keep(name, resumes=None)
                stalled = self._stalled(name, "no phase event or new head followed")
                if not self._own_prs(now) and self._branch_pull(name):
                    self._attend(
                        name,
                        f"{stalled}; its branch has a pull request no delivers link names, so none is its own",
                        "was nudged with no progress",
                        ask=DELIVERS_LINK_ASK,
                        options=("resume it to re-run deliver", "link the pull request by hand"),
                    )
                else:
                    self._attend(name, f"{stalled}; {self._fault_seen(name, now)}", "was nudged with no progress")
            return
        if refusal:
            latest = (self._comments({"id": name}) or [""])[-1].strip()
            if latest != refusal:
                self._apply(name, {}, refusal)  # the nudge reads the latest comment: make the refusal the latest
        self._send_nudge(name, lambda: self._count_nudge(name, progress))

    def _nudge_key(self, agent: dict[str, Any]) -> tuple[Any, ...]:
        """What a nudge is counted at: the task's progress. A settle at another key follows progress, so it is nudged anew.
        While a criterion is open the key also names the nudge and which criteria are resolved, so the nudge and the
        resume (`holder_ended`) each keep their own one try."""
        progress = self._progress(agent)
        items = agent.get("criteria", ())
        return ("nudge", tuple(resolved(item) for item in items), progress) if open_criteria(items) else progress

    def _count_nudge(self, name: str, key: tuple[Any, ...]) -> None:
        self._memory.keep(name, resumes=self._memory.tally(key, _ONE_TRY), nudged=self._wall())

    def _stalled(self, name: str, since: str) -> str:
        """The stall a park after a spent nudge names: the nudge, when it was sent, and `since`, what never followed it."""
        at = self._memory.of(name).get("nudged")
        sent = f", sent {datetime.fromtimestamp(at, _FREEZE_ZONE):%Y-%m-%d %H:%M %Z}" if at else ""
        return f"{SPENT_NUDGE}{sent}: {since}"

    def _branch_pull(self, name: str) -> bool:
        """Whether a pull request, in any state, is headed by the branch `name` names."""
        keys = self._feed.keys
        pulls = self._store.find(bodies=False) if keys else ()
        return any(keys.for_branch(pull.get("headRefName")) == name for pull in pulls)

    def _fault_seen(self, name: str, agent: dict[str, Any]) -> str:
        """What the board observed of a task that went idle with no progress, for the ask that names it."""
        if self._own_prs(agent):
            return "its linked pull request has not changed since the nudge, so nothing moved it"
        delivery = self._feed.delivery_phase
        phase = self._feed.machine_task(delivery, name) if delivery else None
        shipped = f"its {delivery} is at {phase['state']}" if phase else f"no {delivery or 'delivery'} ran"
        return f"{shipped} and no pull request has its branch, so nothing shipped"

    def _asking(self, name: str) -> bool:
        """Whether the holder's own park or close is in flight: the task's pending request is an ask, carrying the
        holder's question, or a landed-elsewhere close, neither yet answered by a move or a comment. A nudge park would
        drop either: Needs attention waits on neither."""
        agent = self._feed.task(name, lean=True)
        return agent is not None and getattr(self._request(agent), "kind", "") in ("ask", "landed")

    def _request(self, agent: dict[str, Any]) -> LaneRequest | None:
        """The request the task's History holds for the actor to carry out, None when it holds none or cannot be read."""
        if self._requests is None:
            return None
        try:
            return self._requests.pending(agent["id"], agent.get("entered") or 0.0)
        except Exception as error:
            logger.warning("task actor: cannot read the requests of %s: %s", agent["id"], error)
            self._unsettled = True
            return None

    def _confirmed(self, name: str) -> bool:
        """Whether a settled holder is idle: it runs no background command (a settle's own list of them may be lost, or
        never sent) and `idle` confirms it."""
        try:
            if self._background(name):  # off the lock: it reads the transcript
                raise ValueError(f"{name} has a background command running")
            self._idle(name, "confirm")
        except Exception as error:
            logger.info("task actor: %s settled but its holder was not confirm: %s", name, error)
            with self._lock:
                self._memory.keep(name, busy=True)
            return False
        with self._lock:
            # a deferred settle (busy, admission, an ended wait) run after the session woke again: its next settle comes
            return name not in self._awake

    def _holder_wake(self, name: str, verdict: str) -> None:
        """The actor's own `idle`: `confirm` raises while a delivery or lens of the task runs (a background command is
        `_confirmed`'s), `nudge` wakes the holder with its next step, `resume` starts its session."""
        if verdict == "confirm":
            with self._lock:
                agent = self._feed.task(name, lean=True)
                if agent is not None and self._awaits(agent):
                    raise ValueError(f"{name} has a delivery or lens running")
        elif verdict == "nudge":
            self._wake_nudge(name)
        else:
            self._start_session_of(name)

    def _start_session_of(self, name: str) -> None:
        """Reuse the task's live session, else start one on its profile: the session-start service's `Resume`, whose
        new session the resumer pins in place of a dead holder, leaving the task in its lane."""
        if self._resumer is None:
            raise ValueError("no session-start service is configured")
        if refusal := self._refused.get(name):  # an unheld task's resume is told why its Review move was refused
            self._resumer(name, text=_refusal_step(refusal))
        else:
            self._resumer(name)

    def _wake_released(self, name: str, lane: str | None) -> None:
        """A task out of Waiting into Review or In Progress gets its session; a Ready one is the scheduler's."""
        if lane in (self._feed.roles.review, self._feed.roles.working):
            self._start_session_of(name)

    def _wake_nudge(self, name: str) -> None:
        with self._lock:
            agent = self._feed.task(name, lean=True)
            if agent is None or agent["state"] != self._feed.roles.working:
                return  # parked meanwhile: no wake
            at = datetime.fromtimestamp(self._wall(), _FREEZE_ZONE).strftime("%H:%M:%S")
            # leads the step, as a wake line cuts a long value: a step due again is not the words the session already heard
            text = f"{at} nudge: {self._next_step(name, agent)}"
        if not self._holder(name) or self._port.alive(name) is False:
            raise HolderUnreachable(f"{name} is In Progress with no live session to receive its wake")
        if not self._wake_holder(name, HOLDER_RESUME, text):
            raise ValueError("the log refused the wake")

    def _next_step(self, name: str, agent: dict[str, Any]) -> str:
        """What a holder is woken with: the recorded Review refusal, else its open phase and state, then each open
        criterion by number and text."""
        refusal = self._refused.get(name)
        step = _refusal_step(refusal) if refusal else self._phase_step(name)
        if opened := open_criteria(agent.get("criteria", ())):
            step += "; open criteria: " + "; ".join(f"#{n} {text[:_CRITERION_CHARS]}" for n, text in opened)
        return step

    def _phase_step(self, name: str) -> str:
        for parent, links in self._links.items():
            if not (phase := self._phase(parent, name)):
                continue
            for link in links:
                if link["state"] == phase["state"]:
                    placed = self._feed.machine_task(link["machine"], name)
                    return f"continue the {link['machine']} phase" + (f" at {placed['state']}" if placed else "")
        return "continue the task's work"

    def _send_nudge(self, name: str, count: Callable[[], None]) -> None:
        """Send the holder's nudge, once: one that fails is the holder's loss, which `_nudge_failed` answers, since a
        holder whose nudge was lost settles no more and no later settle comes."""
        try:
            self._idle(name, "nudge")
        except Exception as error:
            logger.info("task actor: %s settled but its holder was not nudged: %s", name, error)
            self._nudge_failed(name, error)
            return
        with self._lock:
            count()

    def _nudge(self, name: str, opened: list[tuple[int, str]], key: tuple[Any, ...], wait_ended: bool) -> None:
        """Nudge an idle holder whose criteria are open; its message names them. The next idle with no progress
        (`_nudge_key`) moves the task to Needs attention with them as the question. A holder still busy (`confirm` raises)
        settles again and costs no nudge, and the wake of an ended wait restarts the count."""
        if not self._confirmed(name):
            return
        asking = self._asking(name)
        with self._lock:
            _, count = self._memory.resumes(name, key)
            if wait_ended:  # an awaited CI result is the wake, not a settle with no progress
                count = 0
            if count >= _ONE_TRY:
                now = self._feed.task(name, lean=True)
                if not now or now["state"] != self._feed.roles.working or asking or name in self._awake:
                    return  # it left In Progress, is parking or closing itself, or woke since its confirm
                if derivation.unmet(self._port, now):
                    return  # it waits on a dependency, whose finish is its next event
                self._memory.keep(name, resumes=None)
                listing = "; ".join(f"#{number} {text}" for number, text in opened)
                self._attend(
                    name,
                    self._stalled(name, "no criterion checked or struck through, phase event or new head followed"),
                    "has open criteria",
                    ask=f"Open: {listing}. Which will you resolve, strike through or rescope?",
                )
                return
        self._send_nudge(name, lambda: self._count_nudge(name, key))

    def _nudge_failed(self, name: str, error: Exception) -> None:
        """A holder no session can reach is resumed once, as `holder_ended` resumes one, which parks the task only when no
        session can start; any other failure parks it with the reason; a task no longer In Progress needs neither, and
        one whose own park or close is in flight (`_asking`) is left for its answer."""
        if self._asking(name):
            return
        with self._lock:
            agent = self._feed.task(name, lean=True)
            if agent is None or agent["state"] != self._feed.roles.working:
                return
            if not isinstance(error, HolderUnreachable):
                self._attend(name, f"its holder's nudge failed: {error}", "could not be nudged")
                return
        self.holder_ended(name, unreachable=True)

    def _attend(
        self,
        name: str,
        why: str,
        what: str = "was resumed with no progress",
        ask: str = DEFAULT_ASK,
        options: Sequence[str] = DEFAULT_OPTIONS,
        again: Callable[[], None] | None = None,
        unstarted: bool = False,
    ) -> bool:
        """Park `name` in Needs attention; False only when the board's lock held the write up. `again` retries it; with
        none, the park itself is tried again while the task stays in its lane, a derive being no retry of an event's park.
        The ask of an `unstarted` park, one for a session that could not start, is kept: the holder at work lifts it."""
        agent = self._feed.task(name, lean=True)
        attention = self._feed.roles.attention
        if agent is None or attention is None:
            return True
        lane, explicit, entered = agent["state"], again is not None, derivation.entered(agent)
        again = again or (lambda: self._attend_again(name, (lane, entered), why, what, ask, options, unstarted))
        conflicting = derivation.pr_conflicting(self._port, agent)
        reason = attention_reason(
            f"{name} {what}",
            f"{why}. {conflicting[1]} Rebase it on origin/main first" if conflicting else why,
            options,
            ask,
        )
        written = self._apply(
            name,
            {"status": attention},
            reason,
            again=again,
        )
        if written.ok and unstarted:
            # the ask as the board stores it, so a later ask that replaces it is told apart
            asked = operator_ask.parse(reason) or operator_ask.fallback_ask(reason)
            self._memory.keep(name, start_ask=operator_ask.render(asked))
            self._start_asked.add(name)
        if not written.ok and not written.transient:
            self._unmoved(name, f"{name} {what}: {why}: not parked: {written.output}")
        longest = max(LOCK_BACKOFF_S, default=None)
        if written.transient and not explicit and longest is not None and name not in self._lock_tries:
            self._retry_after(longest, again)  # the backoffs ran out with no timer armed: a lock that long retries
        return not written.transient

    def _park_start(
        self,
        name: str,
        why: str,
        what: str,
        asking: tuple[str, Sequence[str]],
        board_fault: bool,
        again: Callable[[], None] | None = None,
    ) -> bool:
        """Park `name`, whose session could not start: in Waiting on the next StarPulse deploy when the board was at
        fault, so a fix resumes it on its own; otherwise, or when the board refuses that park, in Needs attention with
        `asking`'s question and options. A task whose holder is under restart, or live and at work, is not parked: the
        failed start was a competing one. False only when the board's lock held the write up."""
        agent = self._feed.task(name, lean=True)
        at_work = name in self._at_work and self._port.alive(name) is True
        if agent is not None and (at_work or self._under_restart(name, agent)):
            logger.info("task actor: %s is not parked for a failed start, its holder carries on: %s", name, why)
            return True
        waiting = self._feed.roles.waiting
        if board_fault and self._deployed and waiting is not None:
            event = {"id": self._deployed, "kind": "event", "subject": self._deployed}
            written = self._apply(
                name,
                {"status": waiting, "startCriteria": [event]},
                f"{name} {what}: {why}. It waits on the next StarPulse deploy.",
                again=again,
            )
            if written.ok or written.transient:
                return written.ok
        ask, options = asking
        return self._attend(name, why, what, ask, options, again=again, unstarted=True)

    def _attend_again(
        self,
        name: str,
        visit: tuple[str, float],
        why: str,
        what: str,
        ask: str,
        options: Sequence[str],
        unstarted: bool = False,
    ) -> None:
        """Retry a park the board's lock held up, while the task is still in the visit (lane and entry time) it began in."""
        with self._lock:
            agent = self._feed.task(name, lean=True)
            if agent is not None and (agent["state"], derivation.entered(agent)) == visit:
                self._attend(name, why, what, ask, options, unstarted=unstarted)

    def _settle_busy(self, data: dict[str, Any]) -> None:
        name = data["id"]
        if not self._memory.has(name, "busy"):
            return
        if data.get("machine") != HARNESS_MACHINE:
            self._memory.keep(name, busy=None)
            self._queue(name, lambda: self.holder_settled(name))
        elif (data.get("agent") or {}).get("state") == "active":  # the session works again, so a settle will follow
            self._memory.keep(name, busy=None)

    def _settle_busy_hold(self, name: str) -> None:
        if self._memory.has(name, "busy"):
            self._memory.keep(name, busy=None)
            self._queue(name, lambda: self.holder_settled(name))

    def _settle_awaited(self, name: str) -> None:
        if name in self._unread_settles:
            self._unread_settles.discard(name)
            self._queue(name, lambda: self.holder_settled(name, wait_ended=True))
            return
        memory = self._memory.of(name)
        if "awaited" not in memory:
            return
        agent = self._feed.task(name, lean=True)
        if agent is None:
            self._memory.keep(name, awaited=None)
        elif not self._awaits(agent):
            self._memory.keep(name, awaited=None)
            if "resume_held" in memory:
                self._queue(name, lambda: self.holder_ended(name, wait_ended=True))
            else:
                self._queue(name, lambda: self.holder_settled(name, wait_ended=True))

    def _arm_run_end(self, name: str) -> None:
        """Read `name`'s held settle again when its delivery run can no longer be running: a lost finish is no event."""
        delivery = self._feed.delivery_phase
        placed = self._feed.machine_task(delivery, name) if delivery else None
        if placed and (left := _run_left(placed, self._wall())):
            self._retry_after(left, self._end_run, name)

    def _end_run(self, name: str) -> None:
        with self._lock:
            self._settle_awaited(name)

    def _progress(self, agent: dict[str, Any]) -> tuple[Any, ...]:
        """What a task's progress reads: each submachine placement and the time of its last step, and the head of each own
        pull request; the harness machine's session events are the settles themselves, and a `HOLDER_RESUME` is the
        resume itself, so they are none, nor is a placement it alone made."""
        name = agent["id"]
        placed = (
            (machine, each["state"], at)
            for machine in sorted(self._feed.machines)
            if machine not in (BOARD, HARNESS_MACHINE)
            and (each := self._feed.machine_task(machine, name))
            and (at := self._last_step(each)) is not None
        )
        return (*placed, *sorted(self._heads(agent).items()))

    @staticmethod
    def _last_step(placement: dict[str, Any]) -> float | None:
        return next((step["at"] for step in reversed(placement["trail"]) if step["event"] != HOLDER_RESUME), None)

    def _awaits(self, agent: dict[str, Any], lenses: bool = True) -> dict[str, Any] | None:
        """The event that ends the wait of a settled task, `{"event", "pr"?}` as the card draws it, None when none
        does: its open pull request's checks still pending (a CI pass,
        fail or merge), a pull request of its own the store holds no record of yet (the record landing), a delivery run
        not yet finished (its `DELIVER_FINISHED`), a task citing
        none whose deliver machine opened its pull request (the cite or the record landing) until the run's
        `DELIVER_FINISHED`, after which a missing link was refused and the holder is nudged to link it, or an unfinished
        placement in an awaited machine (`awaits`): a lens a link of the phase it is in runs, until its exit state (a
        placement left while the task is in no such phase holds nothing), else a machine no link names, until a final
        state. `lenses` False leaves the linked machines out: a settle asks `confirm` whether a lens runs."""
        name = agent["id"]
        own = self._own_prs(agent)
        for url in own:
            state, _, draft, _, mergeable, checks, _, _ = self._pull_state(url)
            unjudged = state == "OPEN" and not draft and checks == "pass" and mergeable not in JUDGED
            if not state or state == "OPEN" and checks == "pending" and mergeable != "CONFLICTING" or unjudged:
                # no state: the pulls consumer lags the delivery; a conflicting head runs no checks; green checks with
                # mergeability still computing hold Review, whose read lands as the event
                found = PULL_URL.fullmatch(url)
                event = "pull request record" if not state else "mergeable" if unjudged else "checks"
                return {"event": event, **({"pr": int(found[2])} if found else {})}
        opening = self._feed.delivery_phase
        delivery = self._feed.machine_task(opening, name) if opening else None
        unlinked = not own and delivery and delivery["state"] in _DELIVERED and not _run_ended(delivery)  # cite lags
        if unlinked or delivery and _run_left(delivery, self._wall()):
            return {"event": "deliver machine"}
        for machine in self._awaiting:
            placed = self._feed.machine_task(machine, name)
            if not placed:
                continue
            named = [
                (parent, link) for parent, links in self._links.items() for link in links if link["machine"] == machine
            ]
            if named:
                if lenses and any(
                    (phase := self._phase(parent, name))
                    and link["state"] == phase["state"]
                    and placed["active"] >= phase.get("since", 0.0)
                    and not link["exits"].get(placed["state"])
                    for parent, link in named
                ):
                    return {"event": f"{machine} machine"}
            elif not any(
                each["id"] == placed["state"] and each["final"]
                for each in self._feed.machines.get(machine, {}).get("states", ())
            ):
                return {"event": f"{machine} machine"}
        return None

    def _comments(self, agent: dict[str, Any]) -> list[str] | None:
        """The texts of the task's comments, oldest first, None when the read fails."""
        try:
            return self._texts(agent)
        except Exception as error:
            logger.warning("task actor: cannot read the comments of %s: %s", agent["id"], error)
            return None

    def _texts(self, agent: dict[str, Any]) -> list[str]:
        comments = (self._read(agent["id"]) or {}).get("comments") or []
        return [str(comment.get("text") or "") for comment in comments]

    def _judged_on(self, name: str) -> str:
        """Each own pull request of `name`, with the head and checks verdict the store holds."""
        agent = self._feed.task(name, lean=True)
        states = {url: self._pull_state(url) for url in self._own_prs(agent)} if agent else {}
        return ", ".join(f"{url} at {state[3][:12]} checks {state[5]}" for url, state in states.items())

    def _write(
        self,
        name: str,
        target: str,
        comment: str,
        observed: float,
        source: str,
        stale: Mapping[str, Any] = {},
        merged: float | None = None,
        timed: bool = False,
        received: float | None = None,
        start: bool = False,
        event: str = "",
        answer: str = "",
        session: str = "",
        wake: bool = True,
    ) -> bool:
        changes = {"status": target, **stale}
        judged_on = self._judged_on(name) if target == self._review else ""  # read before another writer can save
        refusal = self._judged(name, changes, comment)
        held = name in self._refused_moves  # a move the board refused waited on its repair, not on the merge webhook
        begun = self._clock()
        with moved_by(event):  # two events may share an edge, so the History records the one that moved it
            written = (
                refusal if not refusal.ok else self._apply(name, changes, comment, refusal.version, session=session)
            )
        if merged is not None and refusal.ok:
            self._merge_board_write.observe(self._clock() - begun)
        if written.ok and self._recovering:
            logger.error(
                "task actor: start recovery moved %s %s -> %s, a move its lane's events missed", name, source, target
            )
        if written.ok:
            self._refused_moves.discard(name)
            if target == self._review:
                self._refused.pop(name, None)  # the refusal is repaired: a send-back must not resume on it
                logger.info("task actor: %s moved to %s on %s", name, target, judged_on or "no pull request")
            self._landed(self._clock() - observed)
            if (
                merged is not None and timed
            ):  # timed at the lane write, ahead of the hooks that tell the board and holder
                self._merge_move.observe(max(0.0, self._wall() - merged))
                if received is not None and not held and self._receipt_timed.get(name) != received:
                    self._receipt_timed[name] = received
                    self._receipt_done.observe(max(0.0, self._wall() - received))
            roles = self._feed.roles
            if source == roles.waiting and (heard_at := self._heard_at.pop(name, None)) is not None:
                lag = max(0.0, self._wall() - heard_at)
                self._park_release.observe(lag)
                logger.info("task actor: %s released to %s %.1f s after its event", name, target, lag)
            if source == roles.waiting and target == roles.working:
                self._released_visit.add(name)
            if source == roles.waiting and target in (roles.ready, roles.review, roles.working):
                if target == roles.working and self._log is not None:  # held busy until the hook runs, or a restart's
                    self._memory.keep(name, release_due=True)  # until answered; `_resume_dropped` reads it
                self._notice(  # the hook is handed the lane it was released to, so it need not read a loaded board
                    self._release if target == roles.working else lambda task: self._released(task, target),
                    name,
                    "was released but its holder was not told",
                    on_failure=(lambda: self._attend_unstarted(name)) if target == roles.working else None,
                )
            if start and self._launch is not None:  # the operator moved an unheld task in
                self._queue(name, lambda: self._send_launch(name))
            elif answer:
                self._queue(name, lambda: self._follow_answer(name, answer))
            elif (
                wake and target == roles.working and source != roles.waiting
            ):  # a Waiting holder hibernated: it needs a start
                self._notice(
                    self._returned,
                    name,
                    "was sent back but its holder was not told",
                    on_failure=lambda: self.holder_ended(name, unreachable=True),
                )
            if target == roles.done:
                self._close_milestone(name)
            return True
        logger.warning("task actor: %s was not moved to %s: %s", name, target, written.output)
        moved = False
        if written.transient:  # not a refusal: the task stays in its lane and the next pass tries the move again
            self._unsettled = True
            self._tried.pop(name, None)
            exited = self._memory.of(name).get("exited") or {}  # a Board exit goes again on the next pass
            exited.pop(BOARD, None)
            self._memory.keep(name, exited=exited or None)
            return False
        self._refused_moves.add(name)
        if target == self._feed.roles.ready:
            self._hold_for_repair(name, written.output)
        elif target == self._feed.roles.done:
            self._hold_done(name, written.output)
        elif target == self._review and source in (self._feed.roles.working, self._feed.roles.attention):
            self._hold_review(name, written.output)
        elif target == self._review and source == self._feed.roles.ready and written.lint:
            moved = self._park_merged(name, source, target, written.output)
        elif not written.lint and target != self._moves.get((source, self._fault_event(source))):
            faulted = self._feed.task(name, lean=True)
            moved = faulted is not None and self._fault(faulted, f"move {source} to {target}", written.output)
        self._refused_by(written)
        return moved

    def _park_merged(self, name: str, source: str, target: str, refusal: str) -> bool:
        """Move a Ready task whose pull request merged to Needs attention when the board refuses its Review move, naming
        the open criteria: no session holds it to wake, and the scheduler skips a merged Ready task, so it would sit."""
        agent = self._feed.task(name, lean=True)
        if agent is None:
            return False
        opened = "; ".join(f"#{number} {text}" for number, text in open_criteria(agent.get("criteria", ())))
        return self._write_fault(
            agent, f"move {source} to {target}: {refusal}" + (f" (open: {opened})" if opened else "")
        )

    def _refused_by(self, written: Written) -> None:
        with self._metrics:
            self._refusals[written.rule or OTHER_REFUSAL] += 1

    def _close_milestone(self, name: str) -> None:
        """Publish `MILESTONE_CLOSED` when the move of `name` to Done left its milestone
        no open task, which the feed lists as any outside Done and Archived: a retro still open keeps the milestone open."""
        roles = self._feed.roles
        agent = self._feed.task(name, lean=True)
        if agent is None or not (milestone := str(agent.get("milestone") or "")):
            return
        wanted = milestone.casefold()
        for other in self._feed.open_tasks(("milestone",)):
            if other["id"] != name and other["milestone"].casefold() == wanted and other["state"] != roles.done:
                return
        if self._log is not None:
            machine_events.publish(MILESTONE, "MILESTONE_CLOSED", actor=ACTOR, run=milestone, log=self._log)

    def _is_closed(self, target: str) -> bool:
        roles = self._feed.roles
        return roles.roles.get(target) == "final" and target != roles.done

    def _no_move(self, lane: str, event: str, target: str | None) -> str:
        return (
            f"{lane} has no move for {event}" if target is None else f"{event} moves {lane} to {target}, a closed lane"
        )

    def _fault(self, agent: dict[str, Any], step: str, error: object) -> bool:
        """Move the task, naming the failed `step` and `error`, to Needs attention through its fault event, and say whether it
        moved now; with no such move the machine allows, the failure is published (`_unmoved`) and the task keeps its lane.
        A fault is written once: not again on another trigger, and a board write of it that fails is logged and counted
        only."""
        name, lane = agent["id"], agent["state"]
        fault = f"{step}: {error}"
        if self._faults.get(name) == (lane, fault):
            return False
        self._faults[name] = (lane, fault)
        self._unreserve(name)
        logger.error("task actor: fault on %s at %s: %s", name, step, error)
        return self._write_fault(agent, fault)

    def _fault_event(self, lane: str) -> str | None:
        """The event that moves a task of `lane` to Needs attention for a fault: `ACTOR_FAULT` when the machine names it
        for `lane`, else the first event the machine draws from `lane` into its attention state, whatever it calls it."""
        return self._event_into(lane, self._feed.roles.attention, "ACTOR_FAULT")

    def _event_into(self, lane: str | None, target: str | None, named: str) -> str | None:
        """The event that moves a task of `lane` to `target`: `named` when the machine names it for `lane`, else the
        first one it draws, whatever it calls it."""
        if (lane, named) in self._moves:
            return named
        return next(
            (
                event
                for (source, event), to in self._moves.items()
                if source == lane and to == target and ":" not in event
            ),
            None,
        )

    def _unmoved(self, name: str, reason: str) -> None:
        """Publish the failure of `name` on the `task-actor` machine when no move to Needs attention carries it: the
        Recent feed draws it (`ACTOR_FAULT_UNMOVED`), and the task keeps its lane."""
        if self._log is not None:
            machine_events.publish(
                actor_faults.MACHINE,
                machine_events.ACTOR_FAULT_UNMOVED,
                actor=ACTOR,
                task=name,
                data={"reason": reason},
                log=self._log,
            )

    def _write_fault(self, agent: dict[str, Any], fault: str) -> bool:
        """Move the task to Needs attention through its fault event with `fault` as its reason, and say whether it moved;
        a machine with no such move leaves the task and publishes the failure. A task already there keeps its lane and its
        stored ask, and gets the reason as a comment."""
        name, lane = agent["id"], agent["state"]
        event = self._fault_event(lane)
        if event is None:
            self._unmoved(name, fault)
            return False
        reason = f"{FAULT} {fault}"
        dependencies = tuple(agent.get("dependencies", ()))
        if dependencies:  # a fault drops the wait: the reason names them
            reason += f" (was waiting on {', '.join(dependencies)})"
        target = self._moves[(lane, event)]
        changes: dict[str, Any] = {}
        if target != lane:
            changes["status"] = target
            if dependencies:
                changes["dependencies"] = []
        with moved_by(event):
            written = self._apply(name, changes, f"{reason}\n{FAULT_NEXT}")
        if not written.ok:
            logger.warning("task actor: the fault of %s was not written: %s", name, written.output)
            self._refused_by(written)
            self._unmoved(name, f"{fault}: not written: {written.output}")
            return False
        if target != lane:
            self._faults.pop(name, None)
        return target != lane

    def _hold_done(self, name: str, refusal: str) -> None:
        """Record a refused Done move on the task and wake its holder with the refusal, once per refusal: the move is
        tried again when the task or its pull request changes, so without the note and the wake a merged task sits in
        its lane, and without the memo of the note each retry would wake the holder with the same line again."""
        reason = refusal.rstrip(".")
        note = f"{DONE_HELD} {reason}."
        if note in self._comment_texts(name):
            return
        written = self._apply(name, {}, note)
        if not written.ok:
            logger.warning("task actor: the Done refusal of %s was not commented: %s", name, written.output)
        self._wake_holder(name, "DONE_REFUSED", reason)

    def _hold_review(self, name: str, refusal: str) -> None:
        """Comment the refusal of a working task's move to Review on the task and wake its holder with it, once per
        refusal and pull request head: the move is tried again when the task's record or its pull request changes, so
        without the note and the wake a pull request with green checks sits In Progress with the reason only in the
        service log. The note names the head, so a restart, a lane round trip or a refusal that returns does not
        repeat what the task's comments already hold."""
        agent = self._feed.task(name, lean=True)
        reason = refusal.rstrip(".")
        heads = ", ".join(sorted(head[:12] for head in self._heads(agent).values()))
        note = (
            f"Review refused: {reason}. The task actor tries the move again when the task or its pull request changes; "
            f"do not retry it{f' (head {heads})' if heads else ''}"
        )
        self._lint_held[name] = _lint_record(agent)  # an edit that repairs it is a change
        self._refused[name] = note
        if note in self._comment_texts(name):
            return
        # the head goes in the wake too: without it a new head's line repeats the last one byte for byte
        if not self._wake_holder(name, "REVIEW_REFUSED", reason, **({"head": heads} if heads else {})):
            return  # the wake and the note are both tried again on the next change
        written = self._apply(name, {}, note)
        if not written.ok:
            logger.warning("task actor: the Review refusal of %s was not commented: %s", name, written.output)

    def _comment_texts(self, name: str) -> set[str]:
        try:
            comments = (self._read(name) or {}).get("comments") or []
        except Exception as error:  # an unread board comments again, which a repeat costs less than a lost refusal
            logger.warning("task actor: cannot read the comments of %s: %s", name, error)
            return set()
        return {str(comment.get("text") or "").strip() for comment in comments}

    def _wake_holder(self, name: str, event: str, reason: str, **data: str) -> bool:
        """Publish `event` on the task's topic, which the holder's consumer carries (`task.<id>.review_refused`); False
        when the log refused it."""
        # a board whose working state links no phase machine still wakes its holder, on the board's own
        working = phase_machine(self._feed.machines, BOARD, self._feed.roles.working) or BOARD
        if self._log is None:
            return True
        return (
            machine_events.publish(
                working, event, actor=ACTOR, task=name, data={"reason": reason, **data}, log=self._log
            )
            is not None
        )

    def _release(self, name: str) -> None:
        # The hook's return does not prove a session started (it may stop waiting on a start that later fails), and a
        # hook killed at its timeout does not prove none did (its start goes on without it), so the release stays owed
        # until one is heard, and `holder_ended` resumes it once the start bound has passed. Parking on a timeout
        # would leave that session running on a Waiting task.
        admitted = name in self._admitted
        self._admitted.discard(name)  # the board counts the slot from here
        if not self._session_live(name) and not admitted and not self._room(name, "resume"):
            logger.info("task actor: %s is released and its session waits for room", name)
            return  # `holder_ended` starts it, as the release is still owed
        try:
            self._released(name, self._feed.roles.working)
        except Exception as error:
            if not start_requests.transient(str(error)):
                with self._lock:  # a notifier thread, and a memory write replaces the task's whole record
                    self._memory.keep(name, release_due=None)
                raise
            logger.warning("task actor: the release of %s is unanswered, not failed: %s", name, error)
        with self._lock:
            owed = self._memory.has(name, "release_due")  # no SESSION_STARTED yet
        if owed:
            self._retry_later(name, lambda: self._release_unheard(name))

    def _release_unheard(self, name: str) -> None:
        with self._lock:
            if name in self._awake:  # a session at work answers the release, though it took no new prompt
                self._memory.keep(name, release_due=None)
                return
        self.holder_ended(name)

    def _attend_unstarted(self, name: str) -> None:
        with self._lock:
            agent = self._feed.task(name, lean=True)
            if agent is None or agent["state"] != self._feed.roles.working or name not in self._released_visit:
                return
            self._attend(
                name,
                "no session could be started for it",
                "left Waiting but no session started",
                "Start a session on it?",
                ("start it by hand", "rescope the task"),
                unstarted=True,
            )

    def _hold_for_repair(self, name: str, refusal: str) -> None:
        """Leave a task whose release the board refused in its lane and comment the refusal once, no operator
        question: any editor of the record repairs it, and the actor tries the release again when the record changes,
        and at each start."""
        self._lint_held[name] = _lint_record(self._feed.task(name, lean=True))
        note = f"{LINT_REFUSED} {refusal.rstrip('.')}."
        if note in self._comment_texts(name):
            return
        written = self._apply(name, {}, note)
        if not written.ok:
            logger.warning("task actor: the release refusal of %s was not commented: %s", name, written.output)

    def _notice(
        self, hook: Callable[[str], None], name: str, missed: str, on_failure: Callable[[], None] | None = None
    ) -> None:
        """Queue the in-process wake of a task the actor just moved, to run after the move releases the actor's lock; a
        failure is logged, then `on_failure` runs."""
        self._hooked = True

        def run() -> None:
            try:
                hook(name)
            except Exception:  # the move stands; a wake is not part of the write
                logger.exception("task actor: %s %s", name, missed)
                if on_failure is not None:
                    on_failure()

        self._queue(name, run)

    def queued(self, name: str, run: Callable[[], None]) -> None:
        """`_queue` for a caller off the actor, which sees no failure to retry: a `run` the locked database refused runs
        again after each of `LOCK_BACKOFF_S`, ahead of the task's later calls."""

        def retrying() -> None:
            for delay in LOCK_BACKOFF_S:
                try:
                    return run()
                except Exception as error:
                    if "database is locked" not in str(error):
                        raise
                    # adr-exempt: retry
                    time.sleep(delay)
            run()

        self._queue(name, retrying)

    def _queue(self, name: str, run: Callable[[], None]) -> None:
        """Run `run` on a notifier thread, after the actor's lock is released: after the task's notices queued before
        it, and alongside other tasks' notices, so a batch of releases does not wait one hook timeout per task."""
        with self._noticing:
            if self._noticing_ended:
                return  # a stopped actor drains the notices it queued and takes no more
            lane = self._lanes.get(name)
            if lane is not None:
                lane.append((self._wall(), run))  # the notifier serving the task runs it after the ones ahead
                return
            self._lanes[name] = deque([(self._wall(), run)])
            self._notices.put(name)
            if len(self._notifiers) < _NOTIFIERS:
                notifier = threading.Thread(target=self._run_notices, name="task-actor-hooks", daemon=True)
                self._notifiers.append(notifier)
                notifier.start()
        self.turned.set()  # a quiet board takes no turn, so the kept metrics would miss this call

    def _run_notices(self) -> None:
        while (name := self._notices.get()) is not None:
            lane = self._lanes[name]
            while lane:
                try:
                    lane[0][1]()  # stays queued while it runs, so a hung one is still reported
                except Exception:
                    logger.exception("task actor: a queued hook raised; the hooks behind it still run")
                with self._noticing:
                    lane.popleft()
                    if not lane:
                        del self._lanes[name]
                self.turned.set()

    def _hook_since_lines(self) -> list[str]:
        with self._noticing:
            oldest = min((lane[0][0] for lane in self._lanes.values()), default=0)
        return [
            f"# HELP {HOOK_SINCE_METRIC} When the oldest queued or running hook call was queued; 0 when none.",
            f"# TYPE {HOOK_SINCE_METRIC} gauge",
            f"{HOOK_SINCE_METRIC} {oldest:.0f}",
        ]

    def _end_notices(self) -> None:
        """Run the notices already queued, then join the notifiers; a stop calls it."""
        with self._noticing:
            self._noticing_ended = True
            notifiers = tuple(self._notifiers)
            for _ in notifiers:
                self._notices.put(None)
        deadline = time.monotonic() + _NOTICE_JOIN_S
        for notifier in notifiers:
            notifier.join(timeout=max(0.0, deadline - time.monotonic()))
        for _ in self._enders:
            self._ends.put(None)  # after the notifiers, which queue ends
        for ender in self._enders:
            ender.join(timeout=max(0.0, deadline - time.monotonic()))

    def _apply(
        self,
        name: str,
        changes: Mapping[str, Any],
        comment: str,
        over: str = "",
        again: Callable[[], None] | None = None,
        session: str = "",
    ) -> Written:
        # the lane is recorded under the actor, in the History append of its move; no other task's write holds this one up
        return self._feed.record_write(
            name, (ACTOR, session, ""), lambda: self._edit_retrying(name, changes, comment, over, again)
        )

    def _judged(self, name: str, changes: Mapping[str, Any], comment: str) -> Written:
        try:
            return self._judge(name, changes, comment)
        except Exception as error:  # a board that raises refuses like one that answers no
            return Written(False, str(error))

    def _edit_retrying(
        self,
        name: str,
        changes: Mapping[str, Any],
        comment: str,
        over: str = "",
        again: Callable[[], None] | None = None,
    ) -> Written:
        """The board's edit; while SQLite reports the database locked, its next try waits off the actor lock (a timer
        runs `again`, the operation that failed, or derives the task again when lane facts rebuild it, after each of
        `LOCK_BACKOFF_S`), and a lock that outlasts them is `transient`, a failure of
        the database and no refusal of the change."""
        try:
            written = self._edit(name, changes, comment, actor=ACTOR, over=over)
        except Exception as error:  # a board that raises refuses like one that answers no
            written = Written(False, str(error))
        # a lock arrives raised, or as the refusal of the History append that met it
        if written.ok or "database is locked" not in written.output:
            self._lock_tries.pop(name, None)
            return written
        tries = self._lock_tries.get(name, 0)
        self._lock_tries[name] = tries + 1
        if tries < len(LOCK_BACKOFF_S):
            self._retry_after(LOCK_BACKOFF_S[tries], again or self._derive_overdue, *(() if again else (name,)))
        else:
            self._lock_tries.pop(name, None)
        return written._replace(transient=True)

    def _landed(self, seconds: float) -> None:
        with self._metrics:
            at = next((i for i, bound in enumerate(BUCKETS_S) if seconds <= bound), len(BUCKETS_S))
            for i in range(at, len(self._buckets)):
                self._buckets[i] += 1
            self._sum += seconds

    def _note_hold(self, agent: dict[str, Any], reasons: tuple[str, ...], prefix: str = HELD) -> None:
        """Comment the hold's reasons on the task under `prefix`, once until they change: a lane change or a restart
        clears `_tried`, so a comment that is already the task's newest is not written again."""
        name, sent = agent["id"], (agent["state"], "hold", reasons)
        if self._tried.get(name) == sent:
            return
        self._tried[name] = sent
        logger.info("task actor: %s is held: %s", name, "; ".join(reasons))
        comment = _hold_comment(prefix, reasons)
        if (texts := self._comments(agent)) and texts[-1].strip() == comment:
            return
        try:
            written = self._edit(name, {}, comment, actor=ACTOR)
        except Exception as error:
            written = Written(False, str(error))
        if not written.ok:
            logger.warning("task actor: the hold of %s was not written: %s", name, written.output)
            self._refused_by(written)

    def _arm(self, name: str, agent: dict[str, Any], known: Mapping[str, dict[str, Any]] | None = None) -> None:
        """Arm the deadline wait of a task in a lane that waits on `overdue`, when its deadline is still ahead; drop it
        from the wait otherwise. Every derivation re-arms, so a re-park, a new `expect_by` or a dependency's lane
        change moves the deadline."""
        self._deadlines.cancel(name)
        if agent["state"] != self._feed.roles.working:
            self._deadlines.cancel(_STARTED + name)  # a resume's start bound ends with its working visit
        if agent["state"] not in self._timed_lanes:
            self._dates.pop(name, None)
            return
        self._dates[name] = tuple(criteria.expect_dates(agent["start_criteria"]))
        deadline = derivation.deadline(self._ported(known), agent)
        if deadline and deadline[0] > self._wall():
            self._deadlines.arm(name, deadline[0])

    def _owns_failure(self, task_id: str) -> bool:
        if not (self._owner_source and self.reads.watches_main):
            return False
        return str((self._read(task_id) or {}).get("source") or "").startswith(self._owner_source)
