"""The events that tell a task's holder it went idle or died: a harness session settling or ending on the task's
branch, or another session moving the task it parked back to In Progress."""

import logging
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager, nullcontext
from typing import TYPE_CHECKING, Any

import psutil
from sqlalchemy import Engine

from starpulse.contracts.sessions.signals import CLAUDE_CODE
from starpulse.event_log.log import events
from starpulse.event_log.log.events import STREAM as MACHINE_STREAM
from starpulse.event_log.log.lane_events import STREAM as LANE_STREAM
from starpulse.event_log.readmodel.read_model import ReadModel
from starpulse.event_log.schema.tables import BOARD_MACHINE
from starpulse.event_log.sessions import tasks as session_tasks
from starpulse.event_log.wakes.wake import StopEvent

if TYPE_CHECKING:
    from starpulse.board.model.board_feed import BoardFeed
    from starpulse.event_log.log.event_log import Entry, EventLog
    from starpulse.event_log.state.bucket import Bucket

HARNESS_MACHINE = "harness"
SETTLED = "SESSION_SETTLED"
STARTED = "SESSION_STARTED"
ENDED = "SESSION_ENDED"
DISPATCHED = "SESSION_DISPATCHED"
FEEDBACK = "FEEDBACK"
STOPPED = "SESSION_STOPPED"  # a turn's end, which trails a settle and says nothing of whether the session is idle
logger = logging.getLogger(__name__)
#: The most closed-lane tasks one catch-up pass settles: each settle's end hook returns at once, so a day with many
#: tasks closed or archived would otherwise start that many session ends together.
CATCH_UP_ENDS = 25


class HolderUnreachable(ValueError):
    """The idle hook's resume reached no session: a retry on the next settle wakes no one, and none may come."""


def _task_of(entry: Entry, event: str) -> str | None:
    """The task whose branch's session `entry` reports as `event`, else None."""
    fields = entry.fields
    moved = fields.get("machine") == HARNESS_MACHINE and fields.get("event") == event
    return fields.get("task") if entry.stream == MACHINE_STREAM and moved else None


def _session_of(entry: Entry, key: str = "session") -> str:
    """The session a dispatch, a start or an end names under `key` in its data, else empty."""
    return str((entry.fields.get("data") or {}).get(key) or "")


def teller(log: EventLog, feed: BoardFeed) -> Callable[[str, str], None]:
    """What wakes the session holding a task with a reason, on the task's `feedback` topic."""

    def tell(task: str, reason: str) -> None:
        machine = feed.phase_machine or BOARD_MACHINE
        events.publish(machine, FEEDBACK, actor="starpulse", task=task, data={"reason": reason}, log=log)

    return tell


def dispatcher(
    log: EventLog,
    local_id: Callable[[str], str],
    harness_of: Callable[[str], str] = lambda _session: CLAUDE_CODE,
    others: Mapping[str, Callable[[str], str]] | None = None,
    woken: Callable[[str], str | None] = lambda _task: None,
) -> Callable[..., bool]:
    """What publishes the dispatch of a session to a task, naming the holder it replaces when the caller found one dead
    and whether it is a rebind that leaves a parked task parked, and says whether the log appended it. A dispatch it
    appended also binds the session, by its Claude Code transcript id (`local_id` of the name the dispatch carries), to the
    task, so its spend bills there from its first request, and records the dispatch on that binding; a session
    `local_id` finds no running transcript for, or whose binding fails, is left unbound. It is bound under the harness
    the dispatch names its session started on, else the one `harness_of` the session answers. When `others` holds the
    `local_id` of the harness it started on, that one resolves the id, and `local_id` what it cannot. The binding says
    the session started for what `woken` of the task answers, else `claim`."""

    def dispatch(
        task: str,
        session: str,
        replaces: str,
        rebind: bool,
        started_on: str = "",
        account: str | None = None,
        named: bool = False,
    ) -> bool:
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
            # a chat its own harness has no transcript of yet is still resolved by `local_id`
            resolve = (others or {}).get(started_on, local_id)
            # `named`: the session sent its own id, so it is bound under it whatever a harness has a record of
            local = session if named else resolve(session) or local_id(session)
            harness = started_on or harness_of(local)
            reason = (woken(task) or "claim") if local else None  # none found: the session's own event binds it
            session_tasks.bind(log.engine, harness, local, task, at, dispatch=data, reason=reason, account=account)
        except Exception:
            # The dispatch is on the log: raising would have the caller publish it again.
            logger.warning("holder idle: cannot bind %s to %s", session, task, exc_info=True)
        return True

    return dispatch


def started(engine: Engine, task_id: str) -> bool:
    """Whether a session was ever dispatched to `task_id`: the dispatch its session's binding records, or, for a session
    whose transcript the dispatch found no id for, the dispatch its harness row's steps still hold."""
    if session_tasks.started(engine, task_id):
        return True
    task = ReadModel(engine).machine_task(HARNESS_MACHINE, task_id)
    return task is not None and any(step["event"] == DISPATCHED for step in task["trail"])


#: Seconds before the newest event kept ahead of a boot within which a session's end is the host going down: past
#: systemd's 90 s stop timeout.
_SHUTDOWN_S = 120


def _newest_many(engine: Engine, tasks: Sequence[str], until: float) -> dict[str, tuple[str, dict[str, str], float]]:
    """The newest harness event of each of `tasks` that has one up to `until`, a stop apart, with the data it carried and
    when it occurred: the last of the steps its harness row keeps, a batch of tasks to one lookup."""
    found: dict[str, tuple[str, dict[str, str], float]] = {}
    for task_id, task in ReadModel(engine).machine_agents(HARNESS_MACHINE, tasks).items():
        steps = [step for step in task["trail"] if step["event"] != STOPPED and step["at"] <= until]
        if steps:
            found[task_id] = (steps[-1]["event"], steps[-1].get("data") or {}, steps[-1]["at"])
    return found


def _newest_starts(engine: Engine, tasks: Sequence[str], until: float) -> dict[str, tuple[str, float]]:
    """The session the newest start of each of `tasks` up to `until` names, and when it happened, for each one that names
    a session."""
    found: dict[str, tuple[str, float]] = {}
    for task_id, task in ReadModel(engine).machine_agents(HARNESS_MACHINE, tasks).items():
        starts = [step for step in task["trail"] if step["event"] == STARTED and step["at"] <= until]
        if starts and (session := str((starts[-1].get("data") or {}).get("session") or "")):
            found[task_id] = (session, starts[-1]["at"])
    return found


def waiting(data: dict[str, Any] | None) -> bool:
    """Whether a settle's background tasks include a running one: its session waits on that task, which is no idle, and the
    next settle, after the task ends and its notice wakes the session, is the one that judges it."""
    return any(task.get("status") == "running" for task in (data or {}).get("background_tasks") or ())


def blocked(data: dict[str, Any] | None) -> bool:
    """Whether a settle says a hook kept its turn going; one that does not say so was not blocked."""
    return (data or {}).get("blocked") is True


def _unended_dispatch(engine: Engine, task_id: str, until: float, since: float) -> dict[str, str] | None:
    """The data of the newest dispatch of `task_id` after `since` and up to `until` whose session no later end names,
    whatever harness events its session sent since: its binding's dispatch, unless a step its harness row keeps is an
    end of that session (or of none) at or after the dispatch."""
    task = ReadModel(engine).machine_task(HARNESS_MACHINE, task_id)
    trail = task["trail"] if task else ()
    # A dispatch whose binding failed is on the harness row alone.
    published = [
        {
            "session": step["data"].get("session", ""),
            **{key: step["data"][key] for key in ("replaces", "rebind") if step["data"].get(key)},
            "at": step["at"],
        }
        for step in trail
        if step["event"] == DISPATCHED and since < step["at"] <= until and step.get("data")
    ]
    dispatch = max(
        [*published, *filter(None, [session_tasks.newest_dispatch(engine, task_id, until, since)])],
        key=lambda found: found["at"],
        default=None,
    )
    if dispatch is None:
        return None
    for step in trail:
        named = (step.get("data") or {}).get("session", "")
        if step["event"] == ENDED and dispatch["at"] <= step["at"] <= until and named in (dispatch["session"], ""):
            return None
    return {key: value for key, value in dispatch.items() if key != "at"}


REPLACED = "SESSION_REPLACED"
LANE_ENTERED = "LANE_ENTERED"
HOST_BOOTED = "HOST_BOOTED"


def follow_holder_idle(
    heard: Callable[..., None],
    log: EventLog,
    state: Bucket,
    stop: StopEvent,
    ready: threading.Event,
    working: Callable[[], list[str]],
    unstarted: Callable[[], list[str]] = list,
    closed: Callable[[], list[str]] = list,
    parked: Callable[[], list[str]] = list,
    parked_since: Callable[[], dict[str, float]] = dict,
    gone: Callable[[str], str] = lambda _task: "",
    turn_ended: Callable[[str], bool] = lambda _task: False,
    reviewing: Callable[[], list[str]] = list,
    booted: Callable[[], float] = psutil.boot_time,
    replaying: Callable[[], AbstractContextManager[None]] = nullcontext,
) -> threading.Thread:
    """Call `heard(task, event, at, **fields)` with each event that touches a task's holder, in the tail's order: every harness
    event with the time it happened (`session`, `rebind`, `waiting` and `blocked` on a dispatch, a start, an end and a
    settle: one that waits on a background task of its own, one a hook kept going), and `LANE_ENTERED` with the lane each task entered. A session a dispatch replaces gets
    `SESSION_REPLACED` first, and a task of `closed` whose session ended gets it in place of its end, since a closed lane's
    idle session is not revived. The actor decides what each event means from the task and its session record; this
    follows the log and nothing else. A catch-up event of a task that is judged by none is called with `record=False`: it
    only moves the session's bookkeeping.

    Once `ready` is set (the actor has indexed its tasks) it calls `heard` first, all inside one `replaying` block, with
    what the log holds of the tasks the actor was down for: each task of `working`, `unstarted`, `closed` or `reviewing`
    gets its newest harness event, a `SESSION_STOPPED` aside, with the time it occurred, after the dispatch the actor may
    not have heard (the newest of an In Progress task, whose session no end followed, or of a task `parked_since` names
    for one published since it entered).
    A task of `working` whose newest event is neither a settle, an end nor a dispatch while `turn_ended` reads its holder's
    turn as ended gets a settle: the board dropped that settle, so only the holder's transcript tells. A task of `closed`
    with any newest event but an end gets a settle too, `CATCH_UP_ENDS` of them, the most recently active first: the move
    that closed the lane may have come while the actor was down, and the reaper ends only a session once idle. A task of
    `working` whose newest event is a session's own and whose holder `gone` names (its process died while the actor was
    down, so no exit watch saw it end) gets a `SESSION_ENDED` for that holder, logged, which the live tail then delivers,
    unless its newest `SESSION_STARTED` names another session: that start is heard first, so the actor can give the task to
    it while it runs.
    A task of `working` or `reviewing` that lost its session to the host boot `booted` names gets `HOST_BOOTED` first, with
    that time: its newest event is older than the boot and its holder is gone, or it is an end heard within `_SHUTDOWN_S` of
    the log's last entry before the boot, as the host went down. Nothing is called before `ready`."""
    from starpulse.event_log.metrics.follower_lag import HOLDER_IDLE, Behind

    started = time.time()  # the lookup stops here; the live tail reads what follows
    tail = log.read("holder-idle", [MACHINE_STREAM, LANE_STREAM], live=True)
    behind = Behind(state, HOLDER_IDLE)  # its lag mark, kept in `state`

    def dispatch(task: str, data: dict[str, Any], at: float) -> None:
        if replaces := str(data.get("replaces") or ""):
            heard(task, REPLACED, at, session=replaces)
        heard(task, DISPATCHED, at, session=str(data.get("session") or ""), rebind=bool(data.get("rebind")))

    def handle(entry: Entry) -> None:
        behind.handled(entry.at)
        if entry.stream == LANE_STREAM:
            heard(entry.fields.get("task", ""), LANE_ENTERED, entry.at, lane=entry.fields.get("lane", ""))
            return
        event = entry.fields.get("event")
        if not (task := _task_of(entry, event)):
            return
        at = float(entry.fields.get("time") or entry.at)
        data = entry.fields.get("data") or {}
        if event == DISPATCHED:
            dispatch(task, data, at)
        elif event in (ENDED, STARTED):
            heard(task, event, at, session=_session_of(entry))
        else:
            settled_waiting = event == SETTLED and waiting(data)
            heard(task, event, at, session=_session_of(entry), waiting=settled_waiting, blocked=blocked(data))

    def run() -> None:
        behind.since(started)  # trailing from the call until the lookup below is done
        stop.listen(ready.set)  # a stop wakes the wait below, which then sees it
        if not stop.is_set():
            ready.wait()
        if stop.is_set():
            return

        def replay() -> dict[str, str]:
            """Call `heard` with what the actor was down for; the holders whose process is gone, by their task."""
            tasks, shut, ready_tasks, held = working(), closed(), unstarted(), parked()
            delivered = reviewing()  # no settle is judged in Review: only a holder that ended or is gone
            every = [*tasks, *shut, *ready_tasks, *delivered]
            found = _newest_many(log.engine, every, started)
            newest = {task: found.get(task) or ("", {}, 0.0) for task in every}
            # pinned before any settle, so the settle is judged against the holder the dispatch named
            in_progress = set(tasks) - set(held)  # a Ready task may be one released with its session alive: no pin
            # a parked task has handled each dispatch before it entered its lane, so only a later one can be unheard
            since = parked_since()
            replaced: dict[str, str] = {}  # the holder each dispatch below ends: `gone` may still name it
            for task, (event, newest_data, at) in newest.items():
                if event == DISPATCHED:
                    data: dict[str, str] | None = newest_data
                elif event != ENDED and (task in in_progress or task in since):
                    data = _unended_dispatch(log.engine, task, started, since.get(task, 0.0))
                else:
                    data = None
                if data is not None:
                    replaced[task] = str(data.get("replaces") or "")
                    dispatch(task, data, at or started)
            # a session that started for a task while the actor was down, and so was never pinned, is heard before any
            # end: the actor gives it the task its gone holder leaves, and `gone` then names no holder to end
            for task, (session, at) in _newest_starts(log.engine, [*tasks, *delivered], started).items():
                if session != gone(task):
                    heard(task, STARTED, at, session=session)
            holders = {
                task: holder
                for task in [*tasks, *delivered]
                if newest[task][0] not in ("", ENDED, DISPATCHED)
                and (holder := gone(task))
                and holder != replaced.get(task)  # its dispatch ends that lease; an end here would revive the task
            }
            boot = booted()
            last = ReadModel(log.engine).newest_activity(HARNESS_MACHINE, boot)
            for task in [*tasks, *delivered]:  # before any end below, so the resume it starts is counted anew
                event, _data, at = newest[task]
                down = event == ENDED and last is not None and at >= last - _SHUTDOWN_S
                if at < boot and (task in holders or down):
                    heard(task, HOST_BOOTED, boot)
            # a settle the store failed to append leaves a mid-turn newest event, or none, and only the holder's transcript tells
            lost = {
                task
                for task in tasks
                if newest[task][0] not in (SETTLED, ENDED, DISPATCHED) and task not in holders and turn_ended(task)
            }
            for task in tasks:
                event, data, at = newest[task]
                if event == SETTLED and task not in holders:
                    heard(task, SETTLED, at, waiting=waiting(data), blocked=blocked(data))
                elif task in lost:
                    heard(task, SETTLED, started)
                elif event and event not in (ENDED, DISPATCHED):
                    heard(
                        task, event, at
                    )  # a session at work before this call reads awake until its next harness event
            # newest first: a settle no end followed long ago (its pane already gone) must not take a just-closed task's slot
            ending = sorted(
                (task for task in shut if newest[task][0] not in ("", ENDED)), key=lambda task: -newest[task][2]
            )
            if len(ending) > CATCH_UP_ENDS:
                logger.warning(
                    "holder idle: %d closed-lane sessions to end, ending the %d most recently active",
                    len(ending),
                    CATCH_UP_ENDS,
                )
            for task in ending[:CATCH_UP_ENDS]:
                heard(
                    task, SETTLED, started
                )  # the reaper ends only an idle session, so a turn running now is left alone
            for task in [*shut, *ready_tasks, *delivered]:  # the rest only read awake or not, none is judged
                event, _data, at = newest[task]
                if (
                    event
                    and event not in (ENDED, DISPATCHED)
                    and task not in tasks
                    and task not in ending[:CATCH_UP_ENDS]
                ):
                    heard(task, event, at, record=False)
            for task in [*tasks, *delivered, *shut]:
                event, data, at = newest[task]
                if event == ENDED:
                    heard(task, REPLACED if task in shut else ENDED, at, session=str(data.get("session") or ""))
            return holders

        def follow() -> None:
            # a failed pass raises, and `run_on_wake` reads again before any event is called
            with replaying():
                holders = replay()
            for task, holder in holders.items():  # the event id keeps a pass run again from ending it twice
                once = f"gone-at-start:{task}:{holder}:{started}"
                data = {"session": holder}
                if (
                    events.publish(
                        HARNESS_MACHINE, ENDED, actor="starpulse", task=task, event_id=once, data=data, log=log
                    )
                    is None
                ):
                    logger.warning(
                        "holder idle: cannot end %s, the gone holder of %s, at the start: its process is gone",
                        holder,
                        task,
                    )
                    continue
                logger.info("holder idle: ended %s, the holder of %s, at the start: its process is gone", holder, task)
            behind.at_head()
            tail.run(handle, stop)

        log.run_on_wake(stop, follow, "holder idle: cannot read the settles while the actor was down")

    thread = threading.Thread(target=run, name="board-holder-idle", daemon=True)
    thread.start()
    return thread
