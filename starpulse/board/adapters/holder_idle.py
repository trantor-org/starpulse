"""The events that tell a task's holder it went idle or died: a harness session settling or ending on the task's
branch, or another session moving the task it parked back to In Progress."""

import logging
import threading
import time
from collections.abc import Callable, Sequence
from functools import partial
from typing import TYPE_CHECKING, Any

import psutil
from sqlalchemy import Engine, bindparam, func, select

from starpulse.contracts.signals import CLAUDE_CODE
from starpulse.event_log import events, session_tasks
from starpulse.event_log.events import STREAM as MACHINE_STREAM
from starpulse.event_log.lane_events import STREAM as LANE_STREAM
from starpulse.event_log.readmodel import task_uuid
from starpulse.event_log.tables import events as log_events
from starpulse.event_log.tables import latest_events
from starpulse.event_log.wake import StopEvent
from starpulse.machine_engine.model.state_roles import StateRoles

if TYPE_CHECKING:
    from starpulse.event_log.event_log import Entry, EventLog

HARNESS_MACHINE = "harness"
SETTLED = "SESSION_SETTLED"
ENDED = "SESSION_ENDED"
DISPATCHED = "SESSION_DISPATCHED"
STOPPED = "SESSION_STOPPED"  # a turn's end, which trails a settle and says nothing of whether the session is idle
logger = logging.getLogger(__name__)
#: The most closed-lane tasks one catch-up pass settles: each settle's end hook returns at once, so a day with many
#: tasks closed or archived would otherwise start that many session ends together.
CATCH_UP_ENDS = 25


class HolderUnreachable(ValueError):
    """The idle hook's resume reached no session: a retry on the next settle wakes no one, and none may come."""


class HolderInGrace(ValueError):
    """The idle hook's confirm found the holder busy in a way that may pass unannounced (a `deliver` launched a moment
    ago, say), or got no answer to a read it needs: it is asked again on a clock."""


def _task_of(entry: Entry, event: str) -> str | None:
    """The task whose branch's session `entry` reports as `event`, else None."""
    fields = entry.fields
    moved = fields.get("machine") == HARNESS_MACHINE and fields.get("event") == event
    return fields.get("task") if entry.stream == MACHINE_STREAM and moved else None


def _session_of(entry: Entry, key: str = "session") -> str:
    """The session a dispatch or an end names under `key` in its data, else empty."""
    return str((entry.fields.get("data") or {}).get(key) or "")


def dispatcher(log: EventLog, local_id: Callable[[str], str]) -> Callable[[str, str, str, bool], bool]:
    """What publishes the dispatch of a session to a task, naming the holder it replaces when the caller found one dead
    and whether it is a rebind that leaves a parked task parked, and says whether the log appended it. A dispatch it
    appended also binds the session, by its Claude Code transcript id (`local_id` of the name the dispatch carries), to the
    task, so its spend bills there from its first request; a session `local_id` finds no running transcript for, or
    whose binding fails, is left unbound."""

    def dispatch(task: str, session: str, replaces: str, rebind: bool) -> bool:
        data = {
            "session": session,
            **({"replaces": replaces} if replaces else {}),
            **({"rebind": True} if rebind else {}),
        }
        at = time.time()
        published = events.publish(
            HARNESS_MACHINE, DISPATCHED, actor="starpulse", task=task, now=at, data=data, log=log
        )
        if published is None:
            return False
        try:
            session_tasks.bind(log.engine, CLAUDE_CODE, local_id(session), task, at)
        except Exception:
            # The dispatch is on the log: raising would have the caller publish it again.
            logger.warning("holder idle: cannot bind %s to %s", session, task, exc_info=True)
        return True

    return dispatch


def started(engine: Engine, task: str) -> bool:
    """Whether a session was ever dispatched to `task`: the start event is where its started state is read."""
    c = latest_events.c
    found = (
        select(c.id)
        .where(c.task_uuid == task_uuid.of(task), c.machine == HARNESS_MACHINE, c.event == DISPATCHED)
        .limit(1)
    )
    with engine.connect() as db:
        return db.execute(found).first() is not None


_BATCH = 500
#: Seconds before the log's last entry ahead of a boot within which a session's end is the host going down: past
#: systemd's 90 s stop timeout.
_SHUTDOWN_S = 120
_HARNESS = latest_events.c.machine == HARNESS_MACHINE
_TRAIL = (
    select(latest_events.c.event, log_events.c.fields)
    .select_from(latest_events.outerjoin(log_events, log_events.c.event_id == latest_events.c.event_id))
    .where(
        latest_events.c.task_uuid == task_uuid.of(bindparam("task")),
        _HARNESS,
        latest_events.c.event.in_((DISPATCHED, ENDED)),
        latest_events.c.occurred_at <= bindparam("until"),
        latest_events.c.occurred_at > bindparam("since"),
    )
    .order_by(latest_events.c.occurred_at.desc(), latest_events.c.id.desc())
)


def _newest_many(engine: Engine, tasks: Sequence[str], until: float) -> dict[str, tuple[str, dict[str, str], float]]:
    """The newest harness event of each of `tasks` that has one up to `until`, a stop apart, with the data its log entry
    holds and when it occurred, a batch of tasks to one lookup: a start over every task a day archived cost a lookup each."""
    found: dict[str, tuple[str, dict[str, str], float]] = {}
    for at in range(0, len(tasks), _BATCH):
        chunk = tasks[at : at + _BATCH]
        with engine.connect() as db:
            keyed = task_uuid.tokens(db, chunk)
            rank = func.row_number().over(
                partition_by=latest_events.c.task_uuid,
                order_by=(latest_events.c.occurred_at.desc(), latest_events.c.id.desc()),
            )
            ranked = (
                select(
                    latest_events.c.task_uuid,
                    latest_events.c.event,
                    log_events.c.fields,
                    latest_events.c.occurred_at,
                    rank.label("rank"),
                )
                .select_from(latest_events.outerjoin(log_events, log_events.c.event_id == latest_events.c.event_id))
                .where(
                    latest_events.c.task_uuid.in_(list(keyed)),
                    _HARNESS,
                    latest_events.c.event != STOPPED,
                    latest_events.c.occurred_at <= until,
                )
                .subquery()
            )
            for row in db.execute(select(ranked).where(ranked.c.rank == 1)):
                for key in keyed[row.task_uuid]:
                    found[key] = (row.event, (row.fields or {}).get("data") or {}, row.occurred_at)
    return found


def _waiting(data: dict[str, Any] | None) -> bool:
    """Whether a settle's background tasks include a running one: its session waits on that task, which is no idle, and the
    next settle, after the task ends and its notice wakes the session, is the one that judges it."""
    return any(task.get("status") == "running" for task in (data or {}).get("background_tasks") or ())


def _unended_dispatch(engine: Engine, task: str, until: float, since: float) -> dict[str, str] | None:
    """The data of the newest dispatch of `task` after `since` and up to `until` whose session no later end names,
    whatever harness events its session sent since: one indexed lookup."""
    ends: list[str] = []
    with engine.connect() as db:
        for event, fields in db.execute(_TRAIL, {"task": task, "until": until, "since": since}):
            session = str(((fields or {}).get("data") or {}).get("session") or "")
            if event == ENDED:
                ends.append(session)
            else:
                return None if any(end in (session, "") for end in ends) else (fields or {}).get("data") or {}
    return None


def follow_holder_idle(
    settled: Callable[[str], None],
    log: EventLog,
    stop: StopEvent,
    ready: threading.Event,
    working: Callable[[], list[str]],
    ended: Callable[[str], None] = lambda _task: None,
    entered: Callable[[str], None] | None = None,
    moved: Callable[[str, str], None] = lambda _task, _lane: None,
    dispatched: Callable[[str, str, bool], None] = lambda _task, _session, _rebind: None,
    lease_ended: Callable[[str, str], None] = lambda _task, _session: None,
    unstarted: Callable[[], list[str]] = list,
    closed: Callable[[], list[str]] = list,
    covered: Callable[[str, float], bool] = lambda _task, _at: False,
    parked: Callable[[], list[str]] = list,
    parked_since: Callable[[], dict[str, float]] = dict,
    moved_in: Callable[[], dict[str, float]] = dict,
    session: Callable[[str, str, float], None] = lambda _task, _event, _at: None,
    gone: Callable[[str], str] = lambda _task: "",
    turn_ended: Callable[[str], bool] = lambda _task: False,
    queue: Callable[[str, Callable[[], None]], None] = lambda _task, run: run(),
    reviewing: Callable[[], list[str]] = list,
    rebooted: Callable[[str, float], None] = lambda _task, _boot: None,
    booted: Callable[[], float] = psutil.boot_time,
    *,
    roles: StateRoles,
) -> threading.Thread:
    """Call `settled` with the task of each session that settles, and `entered` (`settled` when none) with each task
    moved from a parked lane to In Progress, after this call, within the event's own latency; call `ended` with the task
    of each session whose process ends, `lease_ended` first with that task and the session, `dispatched` with the task,
    session and rebind flag of each dispatch, `session` with the task, event and time it happened of each harness event first, in the tail's order (and with each looked-up task's newest one), and `moved` with each task and the lane it entered. The mover may not be the holder, which settled when it
    parked the task and settles no more, so the move is the only event that tells it. A task parked before this call
    and moved after a server restart is seen when `parked` names it: the lane map starts with those tasks in a parked lane.
    `parked` is read at this call, after the live tail takes its start, so a move made while the follower starts is read from the tail.

    Once `ready` is set (the actor has indexed its tasks) it also calls `settled` once with each task of `working`
    whose newest harness event before this call, a `SESSION_STOPPED` aside, is a settle (`settled`) or an end (`lease_ended` with the session its entry names, then `ended`; a task of `closed` gets only `lease_ended`, since a closed lane's idle session is not revived):
    its holder settled or died while the actor was down and was not started again since. So does a task of `working` whose
    newest such event is neither a settle, an end nor a dispatch while `turn_ended` reads its holder's turn as ended: the
    board dropped that settle (its store refused the append), so only the holder's transcript tells. The cost is one indexed lookup per working task, never a read of
    the stream. A settle `covered` says a nudge or end sent since already answers (it came while that nudge was in flight, as a Stop hook's
    second turn does) is not called. A task of `closed` (an open one in a lane that ends its idle session) gets the same `settled` call for any newest
    event but an end or a covered one, the `CATCH_UP_ENDS` of them with the newest such event only, which ends its session once idle: the move that closed the lane may have come while the actor was down, or its end
    been lost at a stop. It calls `dispatched` (`lease_ended` first for a dead holder it replaces) with each task of `working` or
    `unstarted` whose newest such event is a dispatch, or, for an In Progress task (`working` but not `parked`), whose newest
    dispatch no end of its session followed, even once that session started: the actor was down for it and may have pinned
    no session since, and a re-pin of the session that holds the task changes nothing. So does a task `parked_since` names
    (a Needs attention one, and when it entered) for a dispatch published since then: the one that carried its answer,
    unheard if the actor was replaced. These calls come before any `settled`. A task of `moved_in` (In Progress, its last lane change from a parked lane, and when) whose newest such
    event is older than the move is woken through `entered`, which a live tail never reads for a move made while the actor was down: its holder, not heard since, is woken once the actor is indexed, again at each start until it is. A task of
    `working` whose newest such event is a session's own (no end or dispatch, and not none), and whose holder `gone` names (its process died
    while the actor was down, so no exit watch saw it end), gets a `SESSION_ENDED` for that holder, logged, in place of
    any settle: the live tail then ends its lease and its task as for any end. Nothing is called before `ready`, and the live tail's rows wait for it.

    A task of `working` or `reviewing` that lost its session to the host boot `booted` names is told to `rebooted` first, with
    that time: its newest event is older than the boot and its holder is gone, or it is an end heard within
    `_SHUTDOWN_S` of the log's last entry before the boot, as the host went down.

    Each call that settles, enters, dispatches or ends a holder goes through `queue` under its task, in the order above for
    that task: a holder hook takes seconds, so one run on this thread holds every other task's behind it, and
    `covered` is read when the settle runs, not when it is queued."""
    from starpulse.event_log.event_log import Tail  # the server imports no database stack until a store opens
    from starpulse.event_log.follower_lag import HOLDER_IDLE, Behind

    started = time.time()  # the lookup stops here; the live tail reads what follows
    # a machine with no such lane has no move into work from a parked one for the follower to hear
    attention = roles.attention or ""
    working_lane = roles.working
    parked_lanes = {lane for lane in (attention, roles.waiting, roles.done) if lane}
    tail = Tail.live(log, MACHINE_STREAM, streams=[MACHINE_STREAM, LANE_STREAM])
    try:  # after the tail's start, so a move between the two is read from the tail, not lost
        lanes = dict.fromkeys(parked(), attention) if attention else {}
    except Exception as exc:  # the store is unreachable: `follow` reads the parked tasks once it is back
        logger.warning("holder idle: cannot read the parked tasks at the start: %s", exc)
        lanes = {}
    behind = Behind(log, HOLDER_IDLE)

    def settle(task: str, at: float) -> None:
        if not covered(task, at):
            settled(task)

    def enter(task: str) -> None:
        queue(task, partial(entered or settled, task))

    def dispatch(task: str, data: dict[str, Any]) -> None:
        if replaces := str(data.get("replaces") or ""):
            queue(task, partial(lease_ended, task, replaces))
        queue(task, partial(dispatched, task, str(data.get("session") or ""), bool(data.get("rebind"))))

    def end(task: str, holder: str, revive: bool = True) -> None:
        queue(task, partial(lease_ended, task, holder))
        if revive:
            queue(task, partial(ended, task))

    def handle(entry: Entry) -> None:
        behind.handled(entry.at)
        if entry.stream == LANE_STREAM:
            task, lane = entry.fields.get("task", ""), entry.fields.get("lane", "")
            if lane == working_lane and lanes.get(task) in parked_lanes:
                enter(task)
            lanes[task] = lane
            moved(task, lane)
            return
        if task := _task_of(entry, entry.fields.get("event")):
            session(task, entry.fields["event"], float(entry.fields.get("time") or entry.at))
        if task := _task_of(entry, SETTLED):
            if not _waiting(entry.fields.get("data")):
                queue(task, partial(settle, task, entry.at))
        elif task := _task_of(entry, DISPATCHED):
            dispatch(task, entry.fields.get("data") or {})
        elif task := _task_of(entry, ENDED):
            end(task, _session_of(entry))

    def run() -> None:
        behind.since(started)  # trailing from the call until the lookup below is done
        stop.listen(ready.set)  # a stop wakes the wait below, which then sees it
        if not stop.is_set():
            ready.wait()
        if stop.is_set():
            return

        def follow() -> None:
            # a failed pass raises, and `run_on_wake` reads again before any settle is called
            tasks, shut, ready_tasks, held = working(), closed(), unstarted(), parked()
            for task in held if attention else ():
                lanes.setdefault(task, attention)
            delivered = reviewing()  # no settle is judged in Review: only a holder that ended or is gone
            every = [*tasks, *shut, *ready_tasks, *delivered]
            found = _newest_many(log.engine, every, started)
            newest = {task: found.get(task) or ("", {}, 0.0) for task in every}
            for task, (event, _data, at) in newest.items():
                session(task, event, at)  # a session at work before this call reads awake until its next harness event
            # pinned before any settle, so the settle is judged against the holder the dispatch named
            in_progress = set(tasks) - set(held)  # a Ready task may be one released with its session alive: no pin
            # a parked task has handled each dispatch before it entered its lane, so only a later one can be unheard
            since = parked_since()
            replaced: dict[str, str] = {}  # the holder each dispatch below ends: `gone` may still name it
            for task, (event, newest_data, _at) in newest.items():
                if event == DISPATCHED:
                    data: dict[str, str] | None = newest_data
                elif event != ENDED and (task in in_progress or task in since):
                    data = _unended_dispatch(log.engine, task, started, since.get(task, 0.0))
                else:
                    data = None
                if data is not None:
                    replaced[task] = str(data.get("replaces") or "")
                    dispatch(task, data)
            holders = {
                task: holder
                for task in [*tasks, *delivered]
                if newest[task][0] not in ("", ENDED, DISPATCHED)
                and (holder := gone(task))
                and holder != replaced.get(task)  # its dispatch ends that lease; an end here would revive the task
            }
            boot = booted()
            with log.engine.connect() as db:
                last = db.execute(select(func.max(log_events.c.at)).where(log_events.c.at < boot)).scalar()
            for task in [*tasks, *delivered]:  # before any end below, so the resume it starts is counted anew
                event, _data, at = newest[task]
                down = event == ENDED and last is not None and at >= last - _SHUTDOWN_S
                if at < boot and (task in holders or down):
                    queue(task, partial(rebooted, task, boot))
            # a settle the store failed to append leaves a mid-turn newest event, or none, and only the holder's transcript tells
            lost = {
                task
                for task in tasks
                if newest[task][0] not in (SETTLED, ENDED, DISPATCHED) and task not in holders and turn_ended(task)
            }
            # a task moved from a parked lane while no follower read the move (a restart) wakes its holder like a live move does
            woken = {
                task
                for task, at in moved_in().items()
                if task in newest
                and newest[task][0] not in (ENDED, DISPATCHED)
                and newest[task][2] < at
                and task not in holders
            }
            for task in woken:
                enter(task)
            for task in [
                task
                for task in tasks
                if task not in woken
                and (
                    (newest[task][0] == SETTLED and not _waiting(newest[task][1]) and task not in holders)
                    or task in lost
                )
            ]:
                event, _data, at = newest[task]
                queue(task, partial(settle, task, at) if event == SETTLED else partial(settled, task))
            # newest first: a settle no end followed long ago (its pane already gone) must not take a just-closed task's slot
            # a settle an end already answered is skipped: the reaper kept that session busy, and its next settle ends it
            ending = sorted(
                (task for task in shut if newest[task][0] not in ("", ENDED) and not covered(task, newest[task][2])),
                key=lambda task: -newest[task][2],
            )
            if len(ending) > CATCH_UP_ENDS:
                logger.warning(
                    "holder idle: %d closed-lane sessions to end, ending the %d most recently active",
                    len(ending),
                    CATCH_UP_ENDS,
                )
            for task in ending[:CATCH_UP_ENDS]:
                queue(
                    task, partial(settled, task)
                )  # the reaper ends only an idle session, so a turn running now is left alone
            for task in [task for task in [*tasks, *delivered, *shut] if newest[task][0] == ENDED]:
                end(task, str(newest[task][1].get("session") or ""), revive=task not in shut)
            for task, holder in holders.items():  # the event id keeps a pass run again from ending it twice
                once = f"gone-at-start:{task}:{holder}:{started}"
                data = {"session": holder}
                if (
                    events.publish(
                        HARNESS_MACHINE, ENDED, actor="starpulse", task=task, event_id=once, data=data, log=log
                    )
                    is None
                ):
                    logger.warning("holder idle: cannot end %s, the gone holder of %s, at the start", holder, task)
                    continue
                logger.info("holder idle: ended %s, the holder of %s, at the start: its process is gone", holder, task)
            behind.caught_up()
            tail.run(handle, stop)

        log.run_on_wake(stop, follow, "holder idle: cannot read the settles while the actor was down")

    thread = threading.Thread(target=run, name="board-holder-idle", daemon=True)
    thread.start()
    return thread
