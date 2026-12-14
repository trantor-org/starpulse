"""Move a task between lanes, dispatch a session to it and start a session on it."""

import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from starpulse.board.model import criteria
from starpulse.board.model.board_feed import BoardFeed
from starpulse.board.model.seam import (
    AGENT,
    OPERATOR,
    AssigneeWriter,
)
from starpulse.contracts.adapters import Move, StartFailedError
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
    NotPinned,
    NotStartable,
    Refusal,
    RemoteControlClaim,
    SessionHolds,
    SkillConflict,
    StartAwaitsEvent,
    StartBlocked,
    StartedNotReady,
    StartFailed,
    StartHeld,
    TaskFrozen,
    UnknownHarness,
    UnknownStartMode,
)
from starpulse.contracts.api.dto.requests import (
    TaskStartRequest,
)
from starpulse.contracts.api.dto.results import Dispatched, Started
from starpulse.contracts.harness import Harness
from starpulse.harness_telemetry.model.harnesses import Harnesses
from starpulse.views.application.commands.guard import (
    RELEASED_ASSIGNEE,
    Who,
    held_task,
    not_held,
    taken,
    with_request,
)

if TYPE_CHECKING:  # annotation only: a runtime import would put the scheduler in the Delivery worker's import closure
    pass

lazy from starpulse.sessions.identity import same_session

#: Modes a start accepts; `interactive` is the Start-session default.
_START_MODES = frozenset({"interactive", "headless"})


def column_status(column: str) -> str:
    """The status a board column is written as; the board spells it as its lanes do."""
    return column.replace("_", " ").title()


def started_refusal(feed: BoardFeed, task: str, column: str, started: Callable[[str], bool]) -> Refusal | None:
    """The 409 for a move into Ready, which holds only new work, of a task a session was dispatched to, else None."""
    if column == feed.roles.ready and started(task):
        return StartedNotReady(task=task).refused()
    return None


def move_refusal(agent: dict, task: str, column: str, who: Who) -> Refusal | None:
    """The 409 for a move to `column` that the machine does not offer `who` from the task's state, else None."""
    moves = agent.get("moves", {})
    if column not in moves:
        return NoSuchMove(task=task, state=agent["state"], column=column, moves=sorted(moves)).refused()
    if not (move := Move.read(agent["moves"][column])).permits(who.actor):
        return SkillConflict(error=move.for_actor(who.actor).reason, skill=move.skill).refused()
    return None


def close_refusal(feed: BoardFeed, agent: dict, task: str, who: Who) -> Refusal | None:
    """The refusal of a close of `task` to Done with a reason, which skips the machine's writers, else None.

    The board's machine `policy.close_with_reason` names the roles that close so (`operator`, `actor`, `holder`,
    `non_holder`, `anyone`); a machine that names none lets no one.
    """
    if feed.roles.done not in agent.get("moves", {}):
        return move_refusal(agent, task, feed.roles.done, who)
    allowed = set(feed.roles.policy.get("close_with_reason", ()))
    role = _closing_role(agent, who)
    if "anyone" in allowed or role in allowed:
        return None
    return CloseNotAllowed(task=task, allowed=sorted(allowed), role=role).refused()


def _closing_role(agent: dict, who: Who) -> str:
    if who.actor == OPERATOR:
        return "operator"
    if "/" in who.actor:
        return "actor"
    if who.actor != AGENT or not who.session:
        return ""
    holder = agent.get("assignee") or ""
    return "holder" if holder not in ("", RELEASED_ASSIGNEE) and same_session(holder, who.session) else "non_holder"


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
        if a["state"] == feed.roles.working and same_session(a.get("assignee"), session) and a["id"] != task
    ]
    if not others:
        return None
    return SessionHolds(task=task, holds=others[0]).refused()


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
    """Publish the dispatch of `session` to `task`, which `PATCH /api/tasks/{id}` names as an `assignee` change.

    The task actor pins the session and moves the lane, or, for a `rebind` (a parked session resumed under a new id),
    leaves a Needs attention or Review task where it is; this writes nothing. It refuses, 409, what the actor
    would leave: a task another session holds (unless `replaces`, the `base` assignee, names that holder, whom the
    caller found dead), a session that already holds another task In Progress, a frozen task, a task outside Ready,
    Needs attention and In Progress (Review too for a `rebind`), and a session its harness cannot confirm live. A dispatch the event log did not append is a
    502, never a 202.
    """
    if dispatch is None:
        raise NoDispatchEvents(claim=False).refused()
    if refused := claimer_refusal(task, session, started, entrypoint, live):
        raise refused
    if (agent := held_task(feed, task)) is None:
        raise not_held(feed, task)
    roles, holder = feed.roles, str(agent.get("assignee") or "")
    if frozen := agent.get("frozen"):
        raise TaskFrozen(task=task, by=frozen["by"], reason=frozen["reason"]).refused()
    if agent["state"] not in (roles.ready, roles.attention, roles.working, *([roles.review] if rebind else [])):
        raise NotDispatchable(task=task, state=agent["state"]).refused()
    if holder and not same_session(holder, session) and not (replaces and same_session(holder, replaces)):
        raise AlreadyHeld(task=task, holder=holder).refused()
    if refused := holding_refusal(feed, task, session):
        raise refused
    if not dispatch(task, session, replaces, rebind):
        raise DispatchNotAppended(task=task, session=session).refused()
    return Dispatched(task=task, session=session)


def _start_refusal(feed: BoardFeed, task: str, agent: dict[str, Any], live: Live | None) -> Refusal | None:
    """Why a session cannot start on `agent`, or None: it is held by a session the harness does not confirm ended
    (`live`), outside the startable states, a Waiting task on an open dependency or a Start Criterion no event has met,
    or a Ready task whose dependencies are unresolved, which the task actor returns to Waiting, where the reaper ends
    the session."""
    startable = feed.roles.startable
    if agent["state"] == feed.roles.working:
        if (holder := agent.get("assignee")) and (live is None or live(str(holder))):
            return StartHeld(task=task, holder=str(holder)).refused()
        return None
    if agent["state"] == feed.roles.review:
        return None  # a closed Review session reopens through a Resume start, which leaves the task in Review
    if agent["state"] not in startable:
        listed = [state for state in feed.roles.roles if state in startable]
        return NotStartable(task=task, state=agent["state"], startable=listed).refused()
    if agent["state"] not in (feed.roles.ready, feed.roles.waiting):
        return None
    waiting = agent["state"] == feed.roles.waiting
    open_dependencies = [dependency for dependency in agent.get("dependencies", ()) if not feed.is_done(dependency)]
    if open_dependencies:
        returns_to = None if waiting else feed.roles.waiting
        return StartBlocked(task=task, state=agent["state"], open=open_dependencies, returns_to=returns_to).refused()
    waits = criteria.subjects(agent.get("start_criteria") or []) if waiting else ()
    if not waits:
        return None
    return StartAwaitsEvent(task=task, state=agent["state"], waits=list(waits)).refused()


@with_request(TaskStartRequest, "Starting a session")
def start_task(
    request: TaskStartRequest,
    task: str,
    feed: BoardFeed,
    assign: AssigneeWriter,
    start_session: Callable[..., str] | None,
    harnesses: Harnesses | None = None,
    clock: Callable[[], float] = time.time,
    live: Live | None = None,
    dispatch: Dispatcher | None = None,
) -> Started:
    """`POST /api/tasks/{id}/start`: start a session for `task` on the model, effort and harness the request names, and pin it
    as the task's holder.

    A changed model or effort is saved through the guarded writer first, and the start names both too, since the service
    reads the task from a board feed that can still show the old ones. `harness` selects which configured harness opens
    the session; `mode` defaults to `interactive`. `at` is when the start began, so the page applies only a refused
    claim made after it.

    A task In Progress starts only when no live session holds it: its claim was never made, the claim TTL released it,
    its assignee is the released marker a release leaves, or the harness confirms its holder's session ended (`live`). A Review task starts a Resume session: it reopens the
    session the task's pull request waits on and leaves the task in Review.

    The pin is the session's dispatch, replacing a holder that is not running. A task whose holder runs keeps it: the
    start reused its session. A pin the event log did not append, or one for a task still Waiting, which the task actor
    ignores, is a 502 naming the running session.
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
    if start_session is None:
        raise NoSessionStart().refused()
    if harnesses is not None and harnesses.harnesses:
        if (chosen := harnesses.harnesses.get(harness)) is None:
            raise UnknownHarness(harness=harness).refused()
        if not chosen.sessions:
            raise HarnessCannotStart(harness=harness, reason=chosen.reason or "").refused()
    if (agent := held_task(feed, task)) is None:
        raise not_held(feed, task)
    if refused := _start_refusal(feed, task, agent, live):
        raise refused
    at = clock()
    if (model, effort or "") != (agent["model"], agent["effort"]):
        taken(assign(task, model, effort, **named))
    reopen = {"verb": "Resume"} if agent["state"] == feed.roles.review else {}
    try:
        try:
            session = start_session(task, harness=harness, mode=mode, model=model, effort=effort, **reopen)
        except TypeError:
            session = start_session(task)  # a one-arg starter from before harness/mode
    except StartFailedError as exc:
        raise StartFailed(reason=str(exc)).refused() from exc
    now = held_task(feed, task) or {}  # read again: the start took a while
    holder = str(now.get("assignee") or "")
    # A running holder keeps its task: the start reused its session and typed nothing, so a dispatch would only arm the
    # actor's wait for it to start. An ended holder is matched by its id alone: every session started for a task shares
    # its name, so `same_session` reads the two as one.
    kept = holder and (holder == session or live is None or live(holder))
    if (
        not kept
        and dispatch is not None
        and (
            not dispatch(task, session, holder, agent["state"] == feed.roles.review)
            or now.get("state") == feed.roles.waiting
        )
    ):
        raise NotPinned(task=task, session=session).refused()
    return Started(task=task, url=session, at=at)
