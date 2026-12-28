"""Move a task between lanes, dispatch a session to it and start a session on it."""

import time
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

from starpulse.board.model import start_criteria
from starpulse.board.model.board_feed import BoardFeed
from starpulse.board.model.writes import AGENT, OPERATOR, Written
from starpulse.contracts.api.dto.errors import (
    AlreadyHeld,
    CloseNotAllowed,
    DispatchNotAppended,
    HarnessCannotStart,
    NoDispatchEvents,
    NoHarness,
    NoSessionStart,
    NoSuchMove,
    NotDispatchable,
    NotLive,
    NotStartable,
    Refusal,
    RemoteControlClaim,
    SessionHolds,
    SkillConflict,
    StartAwaitsEvent,
    StartBlocked,
    StartedNotReady,
    StartHeld,
    TaskFrozen,
    UnknownHarness,
    UnknownStartMode,
)
from starpulse.contracts.api.dto.requests import (
    TaskStartRequest,
)
from starpulse.contracts.api.dto.results import Dispatched, Started
from starpulse.contracts.policies.guards import Move
from starpulse.contracts.sessions.harness import Harness
from starpulse.harness.model.harnesses import Harnesses
from starpulse.machine_engine.model.runner import bars
from starpulse.machine_engine.model.state_roles import ATTENTION, READY, REVIEW, WAITING, WORKING
from starpulse.views.application.commands.guard import (
    Who,
    held_task,
    not_held,
    taken,
    with_request,
)

if TYPE_CHECKING:  # annotation only: a runtime import would put the scheduler in the Delivery worker's import closure
    pass

lazy from starpulse.sessions.identity import conversation, holds

#: Modes a start accepts; `interactive` is the Start-session default.
_START_MODES = frozenset({"interactive", "headless"})


def started_refusal(feed: BoardFeed, task: str, column: str, started: Callable[[str], bool]) -> Refusal | None:
    """The 409 for a move into Ready, which holds only new work, of a task a session was dispatched to, else None."""
    if column == feed.roles.meant(READY) and started(task):
        return StartedNotReady(task=task).refused()
    return None


def move_refusal(task_row: dict, task: str, column: str, who: Who) -> Refusal | None:
    """The 409 for a move to `column` that the machine does not offer `who` from the task's state, else None."""
    moves = task_row.get("moves", {})
    if column not in moves:
        return NoSuchMove(task=task, state=task_row["state"], column=column, moves=sorted(moves)).refused()
    if not (move := Move.read(task_row["moves"][column])).permits(who.actor):
        return SkillConflict(error=move.for_actor(who.actor).reason, skill=move.skill).refused()
    return None


def asked_refusal(feed: BoardFeed, task_row: dict, task: str, column: str, who: Who) -> Refusal | None:
    """The 409 for a move out of the attention lane that every edge `who` writes to `column` refuses with its
    `ask_unanswered` guard, while the parked question's `operator_answer` criterion is unmet, else None."""
    if task_row["state"] != feed.roles.meant(ATTENTION) or not start_criteria.unanswered(
        task_row.get("start_criteria") or []
    ):
        return None
    machine = feed.machines["board"]
    facts = {"ask_unanswered": True}
    edges = [
        move
        for move in machine["transitions"]
        if (move["source"], move["target"]) == (task_row["state"], column)
        and (not (writers := machine["writers"].get(move["event"])) or any(w["actor"] == who.actor for w in writers))
    ]
    # only this fact's `unless` clause is judged here: an `if` on another fact is the board rules' own
    if not edges or not all(bars((move.get("guard") or {}).get("unless"), facts) for move in edges):
        return None
    return SkillConflict(
        error=f"{task} is parked on a question the operator has not answered: it stays in Needs attention until they do",
        skill="",
    ).refused()


def close_refusal(feed: BoardFeed, task_row: dict, task: str, who: Who) -> Refusal | None:
    """The refusal of a close of `task` to Done with a reason, which skips the machine's writers, else None.

    The board's machine `policy.close_with_reason` names the roles that close so (`operator`, `actor`, `holder`,
    `non_holder`, `anyone`); a machine that names none lets no one.
    """
    if feed.roles.resting_end not in task_row.get("moves", {}):
        return move_refusal(task_row, task, feed.roles.resting_end, who)
    allowed = set(feed.roles.policy.get("close_with_reason", ()))
    role = _closing_role(task_row, who)
    if "anyone" in allowed or role in allowed:
        return None
    return CloseNotAllowed(task=task, allowed=sorted(allowed), role=role).refused()


def _closing_role(task_row: dict, who: Who) -> str:
    if who.actor == OPERATOR:
        return "operator"
    if "/" in who.actor:
        return "actor"
    if who.actor != AGENT or not who.session:
        return ""
    holder = task_row.get("assignee") or ""
    return "holder" if holder == who.session else "non_holder"


def done_hint(refused: Refusal, task: str) -> Refusal:
    """`refused`, an agent's refused move to Done, naming the reasoned close `who` may make."""
    hint = f"; you may close {task} with a reason: `board_edit` of {task} with `changes.status` Done and a `reason`"
    return Refusal(refused.status, refused.model.model_copy(update={"error": refused.model.error + hint}))


#: Publishes the dispatch of a session to a task: `(task, session, replaces, rebind)`; whether the log appended it.
Dispatcher = Callable[..., bool]


#: Names the `claude_code.entrypoint` of a session's record, empty when none runs under that id.
Entrypoint = Callable[[str], str]
#: Whether the harness confirms the session an id names is running.
Live = Callable[[str], bool]
#: The entrypoint of a Remote Control child, the session of a project thread.
REMOTE_CONTROL = "sdk-cli"


def is_remote_control(session: str, entrypoint: Entrypoint | None) -> bool:
    """Whether `session` is a Remote Control project-thread session."""
    return bool(session) and entrypoint is not None and entrypoint(session) == REMOTE_CONTROL


def remote_control_refusal(task: str, session: str, entrypoint: Entrypoint | None, started: bool) -> Refusal | None:
    """The 409 for a claim of `task` by a project-thread session, else None: only a board-dispatched session claims a task.

    A started task is never filed Ready, so its answer names the move the actor accepts instead.
    """
    if not is_remote_control(session, entrypoint):
        return None
    return RemoteControlClaim(task=task, session=session, started=started).refused()


def claimer_refusal(
    task: str, session: str, started: bool, entrypoint: Entrypoint | None = None, live: Live | None = None
) -> Refusal | None:
    """Why `session` may claim no task, judged from the session alone: a project-thread one, or one its harness cannot
    confirm live."""
    if refused := remote_control_refusal(task, session, entrypoint, started):
        return refused
    if live is not None and not live(session):
        return NotLive(task=task, not_live=session).refused()
    return None


def holding_refusal(feed: BoardFeed, task: str, session: str) -> Refusal | None:
    """The 409 for a session that already holds a task In Progress other than `task`: a session holds one."""
    others = [
        a["id"]
        for a in feed.open_tasks({"assignee"})  # alone: a whole card also judges each task's `readable` rules
        if a["state"] == feed.roles.meant(WORKING) and a.get("assignee") == session and a["id"] != task
    ]
    if not others:
        return None
    return SessionHolds(task=task, holds=others[0]).refused()


def open_dependencies(feed: BoardFeed, task_row: Mapping[str, Any]) -> list[str]:
    """The dependencies of `task_row` that are neither done nor archived, in their order."""
    dependencies = task_row.get("dependencies", ())
    finished = set(feed.finished(dependencies))
    return [dependency for dependency in dependencies if dependency not in finished]


def lane_refusal(feed: BoardFeed, task: str, task_row: Mapping[str, Any], rebind: bool) -> Refusal | None:
    """The 409 for a task whose lane takes no dispatch: one outside Ready, Needs attention and In Progress (Review too
    for a `rebind`), or a Ready one with open dependencies."""
    roles, state = feed.roles, task_row["state"]
    lanes = (roles.meant(READY), roles.meant(ATTENTION), roles.meant(WORKING))
    if state not in (*lanes, *([roles.meant(REVIEW)] if rebind else [])):
        return NotDispatchable(task=task, state=state).refused()
    if state == roles.meant(READY) and (unfinished := open_dependencies(feed, task_row)):
        return StartBlocked(task=task, state=state, open=unfinished, returns_to=roles.meant(WAITING)).refused()
    return None


def dispatch_task(
    task: str,
    session: str,
    replaces: str,
    feed: BoardFeed,
    dispatch: Dispatcher | None,
    started: bool,
    entrypoint: Entrypoint | None = None,
    live: Live | None = None,
    rebind: bool = False,
) -> Dispatched:
    """Publish the dispatch of `session` to `task`, which `PATCH /api/v1/tasks/{id}` names as an `assignee` change.

    The task actor pins the session and moves the lane, or, for a `rebind` (a parked session resumed under a new id),
    leaves a Needs attention or Review task where it is; this writes nothing. It refuses, 409, what the actor
    would leave: a task another session holds (unless `replaces`, the `base` assignee, names that holder, whom the
    caller found dead), a session that already holds another task In Progress, a frozen task, a task outside Ready,
    Needs attention and In Progress (Review too for a `rebind`), a Ready task with open dependencies, which the task
    actor moves to Waiting, and a session its harness cannot confirm live. A dispatch the event log did not append is a
    502, never a 202.
    """
    if dispatch is None:
        raise NoDispatchEvents(claim=False).refused()
    if refused := claimer_refusal(task, session, started, entrypoint, live):
        raise refused
    if (task_row := held_task(feed, task, lean=True)) is None:
        raise not_held(feed, task)
    holder = str(task_row.get("assignee") or "")
    if frozen := task_row.get("frozen"):
        raise TaskFrozen(task=task, by=frozen["by"], reason=frozen["reason"]).refused()
    if refused := lane_refusal(feed, task, task_row, rebind):
        raise refused
    if holder and holder != replaces and not holds(holder, session, feed.continuation(task)):
        raise AlreadyHeld(task=task, holder=holder).refused()
    if refused := holding_refusal(feed, task, session):
        raise refused
    if not dispatch(task, session, replaces, rebind):
        raise DispatchNotAppended(task=task, session=session).refused()
    return Dispatched(task=task, session=session)


def _start_refusal(feed: BoardFeed, task: str, task_row: dict[str, Any], live: Live | None) -> Refusal | None:
    """Why a session cannot start on `task_row`, or None: it is held by a session the harness does not confirm ended
    (`live`), outside the startable states, a Waiting task on an open dependency or a Start Criterion no event has met,
    or a Ready task whose dependencies are unresolved, which the task actor returns to Waiting, where the reaper ends
    the session."""
    startable = feed.roles.startable
    if task_row["state"] == feed.roles.meant(WORKING):
        holder = str(task_row.get("assignee") or "")
        if holder and (live is None or any(map(live, conversation(holder, feed.continuation(task))))):
            return StartHeld(task=task, holder=str(holder)).refused()
        return None
    if task_row["state"] == feed.roles.meant(REVIEW):
        return None  # a closed Review session reopens through a Resume start, which leaves the task in Review
    if task_row["state"] not in startable:
        listed = [state for state in feed.roles.roles if state in startable]
        return NotStartable(task=task, state=task_row["state"], startable=listed).refused()
    if task_row["state"] not in (feed.roles.meant(READY), feed.roles.meant(WAITING)):
        return None
    waiting = task_row["state"] == feed.roles.meant(WAITING)
    if unfinished := open_dependencies(feed, task_row):
        returns_to = None if waiting else feed.roles.meant(WAITING)
        return StartBlocked(task=task, state=task_row["state"], open=unfinished, returns_to=returns_to).refused()
    waits = start_criteria.subjects(task_row.get("start_criteria") or []) if waiting else ()
    if not waits:
        return None
    return StartAwaitsEvent(task=task, state=task_row["state"], waits=list(waits)).refused()


@with_request(TaskStartRequest, "Starting a session")
def start_task(
    request: TaskStartRequest,
    task: str,
    feed: BoardFeed,
    assign: Callable[..., Written],
    launch: Callable[..., None] | None,
    harnesses: Harnesses | None = None,
    clock: Callable[[], float] = time.time,
    live: Live | None = None,
) -> Started:
    """`POST /api/v1/tasks/{id}:start`: hand the task actor the start of a session for `task` on the model, effort and
    harness the request names, and answer at once: the actor launches it outside the request and pins it as the task's
    holder, and the session link reaches callers as that dispatch event; a launch that fails parks the task.

    A changed model or effort is saved through the guarded writer first, and the start names both too, since the actor
    reads the task from a board feed that can still show the old ones. `harness` selects which configured harness opens
    the session; `mode` defaults to `interactive`. `at` is when the start began, so the page applies only a refused
    claim made after it.

    A task In Progress starts only when no live session holds it: its assignee is empty, or the harness confirms its
    holder's session ended (`live`). A Review task starts a Resume session: it reopens the session the task's pull
    request waits on and leaves the task in Review.
    """
    model, effort = request.model, request.effort
    harness = Harness.CLAUDE_CODE if request.harness is None else request.harness
    mode = "interactive" if request.mode is None else request.mode
    # The page names neither, so the pin is the operator's; a caller naming itself saves it as itself.
    actor = request.actor or (AGENT if request.session else None)
    named = {} if actor is None else {"actor": actor.strip()}
    if not harness:
        raise NoHarness().refused()
    if mode not in _START_MODES:
        raise UnknownStartMode().refused()
    if launch is None:
        raise NoSessionStart().refused()
    if harnesses is not None and harnesses.harnesses:
        if (chosen := harnesses.harnesses.get(harness)) is None:
            raise UnknownHarness(harness=harness).refused()
        if not chosen.sessions:
            raise HarnessCannotStart(harness=harness, reason=chosen.reason or "").refused()
    if (task_row := held_task(feed, task)) is None:
        raise not_held(feed, task)
    if refused := _start_refusal(feed, task, task_row, live):
        raise refused
    at = clock()
    if (model, effort or "") != (task_row["model"], task_row["effort"]):
        taken(assign(task, model, effort, **named))
    verb = "Resume" if task_row["state"] == feed.roles.meant(REVIEW) else "Start"
    launch(task, harness=harness, mode=mode, model=model, effort=effort, verb=verb)
    return Started(task=task, at=at)
