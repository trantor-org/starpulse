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
from starpulse.contracts.api.dto.errors import Refusal, refusal
from starpulse.contracts.api.dto.requests import (
    TaskStartRequest,
)
from starpulse.contracts.api.dto.results import Dispatched, Started
from starpulse.contracts.classification import profile_of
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
        only = f"{task} was started, and Ready holds only new work: move it to In Progress or Needs attention"
        return refusal(409, {"error": only})
    return None


def move_refusal(agent: dict, task: str, column: str, who: Who) -> Refusal | None:
    """The 409 for a move to `column` that the machine does not offer `who` from the task's state, else None."""
    moves = agent.get("moves", {})
    if column not in moves:
        offered = f"its moves are {', '.join(sorted(moves))}" if moves else "it has no moves"
        return refusal(409, {"error": f"{task} cannot move from {agent['state']} to {column}: {offered}"})
    if not (move := Move.read(agent["moves"][column])).permits(who.actor):
        return refusal(409, {"error": move.for_actor(who.actor).reason, "skill": move.skill})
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
    named = ", ".join(sorted(allowed)) or "no one"
    only = f"a close of {task} with a reason is for {named} (its board's policy.close_with_reason): "
    return refusal(409, {"error": f"{only}this write is {role or 'no named role'}"})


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


#: Publishes the dispatch of a session to a task: `(task, session, replaces, rebind)` and, from a start, the `profile` it
#: carried; whether the log appended it.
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
    way = (
        "it was started: from Waiting move it to In Progress and the task actor resumes its session, from any other lane the operator moves it"
        if started
        else "file it Ready and the scheduler dispatches a VM session, which can then claim it"
    )
    only = f"{session} is a Remote Control project-thread session, and only a board-dispatched session claims {task}"
    return refusal(409, {"error": f"{only}: {way}"})


def claimer_refusal(
    task: str, session: str, started: bool, entrypoint: Entrypoint | None = None, live: Live | None = None
) -> Refusal | None:
    """Why `session` may claim no task, judged from the session alone: a project-thread one, or one its harness cannot
    confirm live."""
    if refused := remote_control_refusal(task, session, entrypoint, started):
        return refused
    if live is not None and not live(session):
        only = f"{session} is not a session its harness confirms live: only a running session holds {task}"
        return refusal(409, {"error": only, "not_live": session})
    return None


def holding_refusal(feed: BoardFeed, task: str, session: str) -> Refusal | None:
    """The 409 for a session that already holds a task In Progress other than `task`: a session holds one."""
    others = [
        a["id"]
        for a in feed.open_tasks()
        if a["state"] == feed.roles.working and same_session(a.get("assignee"), session) and a["id"] != task
    ]
    if not others:
        return None
    holds = f"this session already holds {others[0]} In Progress"
    return refusal(409, {"error": f"{holds}: park it, defer it or finish it before dispatching to {task}"})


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
        raise refusal(501, {"error": "this deployment publishes no dispatch events"})
    if refused := claimer_refusal(task, session, started, entrypoint, live):
        raise refused
    if (agent := held_task(feed, task)) is None:
        raise not_held(feed, task)
    roles, holder = feed.roles, str(agent.get("assignee") or "")
    if frozen := agent.get("frozen"):
        why = f"{task} is frozen by {frozen['by']}: {frozen['reason']}"
        raise refusal(409, {"error": f"{why}; it takes no dispatch until they or the operator lift the freeze"})
    if agent["state"] not in (roles.ready, roles.attention, roles.working, *([roles.review] if rebind else [])):
        only = (
            "a session is dispatched only to a Ready, Needs attention or In Progress task, or a Review one it resumes"
        )
        raise refusal(409, {"error": f"{task} is in {agent['state']}: {only}"})
    if holder and not same_session(holder, session) and not (replaces and same_session(holder, replaces)):
        raise refusal(409, {"error": f"{task} is already In Progress, held by {holder}"})
    if refused := holding_refusal(feed, task, session):
        raise refused
    if not dispatch(task, session, replaces, rebind):
        raise refusal(502, {"error": f"the event log refused the dispatch of {session} to {task}: dispatch again"})
    return Dispatched(task=task, session=session)


def _start_refusal(feed: BoardFeed, task: str, agent: dict[str, Any], live: Live | None) -> str | None:
    """Why a session cannot start on `agent`, or None: it is held by a session the harness does not confirm ended
    (`live`), outside the startable states, a Waiting task on an open dependency or a Start Criterion no event has met,
    or a Ready task whose dependencies are unresolved, which the task actor returns to Waiting, where the reaper ends
    the session."""
    startable = feed.roles.startable
    if agent["state"] == feed.roles.working:
        if (holder := agent.get("assignee")) and (live is None or live(str(holder))):
            return (
                f"{task} is held by {holder}: a session starts an In Progress task only once its holder's session ended"
            )
        return None
    if agent["state"] == feed.roles.review:
        return None  # a closed Review session reopens through a Resume start, which leaves the task in Review
    if agent["state"] not in startable:
        listed = [state for state in feed.roles.roles if state in startable]
        names = " or ".join(filter(None, [", ".join(listed[:-1]), *listed[-1:]]))
        return f"{task} is in {agent['state']}: a session starts only a {names} task"
    if agent["state"] not in (feed.roles.ready, feed.roles.waiting):
        return None
    waiting = agent["state"] == feed.roles.waiting
    open_dependencies = [dependency for dependency in agent.get("dependencies", ()) if not feed.is_done(dependency)]
    if open_dependencies:
        on = f"{task} is in {agent['state']} on {', '.join(open_dependencies)}"
        return (
            f"{on}: it starts once that is done"
            if waiting
            else f"{on}: the task actor returns it to {feed.roles.waiting}"
        )
    waits = criteria.subjects(agent.get("start_criteria") or []) if waiting else ()
    if not waits:
        return None
    return f"{task} is in {agent['state']} until {' or '.join(waits)}: it starts once the event arrives"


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

    A changed model or effort is saved through the guarded writer first, and the start names it too, since the service reads
    the task from a board feed that can still show the old profile. `harness` selects which configured harness opens
    the session; `mode` defaults to `interactive`. `at` is when the start began, so the page applies only a refused
    claim made after it.

    A task In Progress starts only when no live session holds it: its claim was never made, the claim TTL released it,
    its assignee is the released marker a release leaves, or the harness confirms its holder's session ended (`live`). A Review task starts a Resume session: it reopens the
    session the task's pull request waits on and leaves the task in Review.

    The pin is the session's dispatch, replacing a holder that is not running. A task whose holder runs keeps it: the
    start reused its session. A pin the event log did not append, or one for a task still Waiting, which the task actor
    ignores, is a 502 naming the running session.
    """
    profile = profile_of(request.model, request.effort) or ""  # a start always names a model
    harness = Harness.CLAUDE_CODE if request.harness is None else request.harness
    mode = "interactive" if request.mode is None else request.mode
    # The page names neither, so the pin is the operator's; a caller naming itself saves it as itself.
    actor = request.actor or (AGENT if request.session else None)
    named = {} if actor is None else {"actor": actor.strip()}
    if not harness:
        raise refusal(400, {"error": "harness must be a non-empty name from agent-harnesses.toml"})
    if mode not in _START_MODES:
        raise refusal(400, {"error": 'mode must be "interactive" or "headless"'})
    if start_session is None:
        raise refusal(404, {"error": "no session-start service is configured (session_start_url)"})
    if harnesses is not None and harnesses.harnesses:
        if (chosen := harnesses.harnesses.get(harness)) is None:
            raise refusal(409, {"error": f"{harness} is not a configured harness"})
        if not chosen.sessions:
            raise refusal(409, {"error": chosen.reason or f"{harness} cannot start a session"})
    if (agent := held_task(feed, task)) is None:
        raise not_held(feed, task)
    if reason := _start_refusal(feed, task, agent, live):
        raise refusal(409, {"error": reason})
    at = clock()
    if profile != agent["profile"]:
        taken(assign(task, profile, **named))
    reopen = {"verb": "Resume"} if agent["state"] == feed.roles.review else {}
    try:
        try:
            session = start_session(task, harness=harness, mode=mode, profile=profile, **reopen)
        except TypeError:
            session = start_session(task)  # a one-arg starter from before harness/mode
    except StartFailedError as exc:
        raise refusal(502, {"error": str(exc)}) from exc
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
            not dispatch(task, session, holder, agent["state"] == feed.roles.review, profile)
            or now.get("state") == feed.roles.waiting
        )
    ):
        raise refusal(502, {"error": f"{task} is running at {session} but was not pinned: start again"})
    return Started(task=task, url=session, at=at)
