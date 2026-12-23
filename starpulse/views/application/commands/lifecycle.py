"""Park a task for a typed reason as a request the task actor carries out."""

import logging
from collections.abc import Callable, Iterable, Mapping
from contextlib import AbstractContextManager, nullcontext
from functools import partial
from typing import TYPE_CHECKING, Any

from starpulse.board.model import start_criteria
from starpulse.board.model.board_feed import BoardFeed
from starpulse.board.model.judge import ask_refusal
from starpulse.board.model.writes import LaneRequest, Written, awaiting, requesting
from starpulse.bridge.alert_rules import unpublished
from starpulse.bridge.last_event import never_fires, readable
from starpulse.contracts.api.dto.errors import (
    AlreadyDone,
    Archived,
    AskNotWithdrawn,
    AskRepeated,
    BlockCycle,
    CriterionChecked,
    CriterionWaitLane,
    InvalidAsk,
    MissingReason,
    NeedsEventSubjects,
    NeedsTaskIds,
    NeverFires,
    NoCriterion,
    NoParkLane,
    NoRecord,
    NotBlockable,
    NotParkable,
    Refusal,
    SelfWait,
    UnknownDependency,
    WaitCycle,
    WaitsOnMilestone,
    WaitsOnOpen,
)
from starpulse.contracts.api.dto.results import Parked
from starpulse.contracts.operator_ask import OperatorAsk, render
from starpulse.contracts.task_events import StartCriterion
from starpulse.contracts.tool_arguments import Checkpoint
from starpulse.views.application.commands.guard import (
    EDIT_LOCK,
    Who,
    current_base,
    held_task,
    holder_refusal,
    is_holder,
    not_held,
    record_written,
    taken,
    writer_wait_refusal,
)

if TYPE_CHECKING:  # annotation only: a runtime import would put the scheduler in the Delivery worker's import closure
    pass

logger = logging.getLogger(__name__)


def _lifecycle_edit(
    feed: BoardFeed,
    task: str,
    column: str,
    who: Who,
    comment: str,
    read: Callable[[str], Mapping[str, Any] | None],
    edit: Callable[..., Written],
    plan: Callable[[dict[str, Any]], dict[str, Any]],
    *,
    request: LaneRequest | None = None,
    afresh: Callable[[str], AbstractContextManager[Any]] = nullcontext,
    waits: Callable[[], Mapping[str, list[str]]] = dict,
) -> Parked:
    """Ask for `task` in `column` in one `edit` of the fields `plan` draws from its current record, as `who`.

    The edit writes no lane: the task actor moves the task. The `request` an edit makes is recorded with it as one typed
    event.

    The board's rules judge the record the edit makes, so a refusal raises their reason and skill with nothing written;
    a `plan` that refuses raises its own. `waits` names what the plan read of the rest of the store, once it has passed.
    """
    with EDIT_LOCK, afresh(task):  # `plan` builds whole fields, so it draws them from the record as it is now
        if (current := read(task)) is None:
            raise NoRecord(task=task).refused()
        changes = plan(dict(current))
        with awaiting(waits(), writer_wait_refusal), requesting(request) if request else nullcontext():
            written = record_written(feed, task, who, lambda: edit(task, changes, comment, actor=who.actor))
    taken(written)
    return Parked(task=task, to=column)


def _wait_on_tasks(feed: BoardFeed, task: str, current: dict[str, Any], ids: Any, state: str) -> dict[str, Any]:
    """The edit that makes the task wait on the tasks `ids` names, kept after the dependencies it has.

    An id `TASK-N#K` waits on the task for its criterion K alone: the edit records that need beside the dependency,
    and the task actor releases the dependent once the criterion is checked, whatever the task still has open."""
    if not (isinstance(ids, list) and ids and all(isinstance(name, str) and name.strip() for name in ids)):
        raise NeedsTaskIds().refused()
    waits, needs = _named_waits(ids)
    for name in waits:
        if name.casefold() == task.casefold():
            raise SelfWait(task=task).refused()
        if refused := _closed(feed, name, "there is nothing to wait for"):
            raise refused
        if route := _route_to(feed, name, task):
            raise WaitCycle(task=task, on=name, chain=[task, *route]).refused()
    for need in needs:
        _open_criterion(feed, need)
    return _past_milestone(feed, task, current, state) | {
        "dependencies": list(dict.fromkeys([*current["dependencies"], *waits])),
        **({"dependencyNeeds": list(dict.fromkeys([*current.get("dependencyNeeds", []), *needs]))} if needs else {}),
    }


def _past_milestone(feed: BoardFeed, task: str, current: Mapping[str, Any], state: str | None) -> dict[str, Any]:
    """The part of a wait on tasks that drops the milestone wait `task` is past; one that still holds it refuses."""
    if milestone := _holding_milestone(feed, task, current, state):
        raise WaitsOnMilestone(task=task, milestone=milestone).refused()
    return {start_criteria.DROP_WAITS: [start_criteria.MILESTONE]}


def _holding_milestone(feed: BoardFeed, task: str, current: Mapping[str, Any], state: str | None) -> str | None:
    """The milestone whose wait still holds `task` in `state`, or None. A Waiting task's does, and a Needs attention
    one's while the milestone has another unfinished task, as an unmet wait can send a task there. A met one holds
    nothing."""
    held = start_criteria.waits(current.get("startCriteria") or [])
    milestone = next((each["subject"] for each in held if each["kind"] == start_criteria.MILESTONE), None)
    roles = feed.roles
    if milestone is None or state == roles.waiting:
        return milestone
    unfinished = state == roles.attention and any(
        other["milestone"].casefold() == milestone.casefold()
        and other["id"].casefold() != task.casefold()
        and other["state"] not in (roles.done, roles.final)
        for other in feed.open_tasks(("milestone",))
    )
    return milestone if unfinished else None


def _named_waits(ids: list[str]) -> tuple[list[str], list[str]]:
    """The tasks `ids` names, and those of its ids that name one criterion (`TASK-N#K`)."""
    named = list(dict.fromkeys(name.strip() for name in ids))
    return list(dict.fromkeys(name.partition("#")[0] for name in named)), [name for name in named if "#" in name]


def _closed(feed: BoardFeed, name: str, done: str) -> Refusal | None:
    if feed.is_done(name):
        return AlreadyDone(task=name, consequence=done).refused()
    if held_task(feed, name) is not None:
        return None
    if feed.is_archived(name):
        return Archived(task=name).refused()
    return not_held(feed, name)


def _route_to(feed: BoardFeed, start: str, target: str) -> list[str] | None:
    """The chain of task ids from `start` through the dependencies each open task names to `target`, or None."""
    start, target = feed.locate(start)[0], feed.locate(target)[0]
    seen, pending = {start.casefold()}, [[start]]
    while pending:
        route = pending.pop(0)
        if route[-1].casefold() == target.casefold():
            return route
        for name in (feed.task(route[-1]) or {}).get("dependencies", ()):
            if name.casefold() not in seen:
                seen.add(name.casefold())
                pending.append([*route, name])
    return None


def dependency_refusal(feed: BoardFeed, names: Iterable[str]) -> Refusal | None:
    """The 422 for a task that would wait on a task nothing answers to, naming each such key, or None: a dependency is a
    row naming a task, archived or not."""
    if unknown := [name for name in dict.fromkeys(names) if not any(feed.locate(name)[1:3])]:
        return UnknownDependency(tasks=unknown).refused()
    return None


def blocks_refusal(feed: BoardFeed, blocks: list[str], dependencies: list[str]) -> Refusal | None:
    """Why a new task depending on `dependencies` cannot block the tasks `blocks` names, or None.

    Each must be open in Ready or a lane a park on a task takes, and none may be a task the new one reaches through its
    dependencies, so the create refuses before writing anything."""
    roles = feed.roles
    lanes = (roles.ready, roles.waiting, roles.working, roles.review, roles.attention)
    for name in dict.fromkeys(blocks):
        if refused := _closed(feed, name, "there is nothing left to block"):
            return refused
        if (agent := held_task(feed, name) or {}).get("state") not in lanes:
            return NotBlockable(task=name, state=agent["state"]).refused()
        for dependency in dependencies:
            if route := _route_to(feed, dependency, name):
                return BlockCycle(on=name, chain=["the new task", *route, "the new task"]).refused()
    return None


def block_tasks(
    feed: BoardFeed,
    task: str,
    blocks: list[str],
    who: Who,
    read: Callable[[str], Mapping[str, Any] | None],
    edit: Callable[..., Written],
) -> dict[str, str]:
    """Add `task` to the dependencies of each task `blocks` names, after the ones it has: the error of each write the
    board refused, by task.

    Each gets the write `park --until-task` makes, so the task actor moves it to Waiting."""
    column = feed.roles.waiting or ""
    unblocked = {}

    def plan(name: str, current: dict[str, Any]) -> dict[str, Any]:
        state = (held_task(feed, name) or {}).get("state")
        return (
            _past_milestone(feed, name, current, state)
            | {"dependencies": list(dict.fromkeys([*current["dependencies"], task]))}
            | _waiting_on_task(current)
        )

    for name in dict.fromkeys(blocks):
        if task in (read(name) or {}).get("dependencies", ()):
            continue  # a create sent again: the task waits on it already, so it takes no second write or comment
        try:
            _lifecycle_edit(feed, name, column, who, f"{task} blocks this task", read, edit, partial(plan, name))
        except Refusal as refused:
            unblocked[name] = refused.model.error
    return unblocked


def _open_criterion(feed: BoardFeed, need: str) -> None:
    """Refuse the dependency need `TASK-N#K` unless the task has a criterion K that is not yet checked."""
    name, _, number = need.partition("#")
    criteria = (feed.task(name) or {}).get("criteria", [])
    if not (number.isascii() and number.isdigit() and 0 < int(number) <= len(criteria)):
        raise NoCriterion(task=name, number=number).refused()
    if criteria[int(number) - 1]["checked"]:
        raise CriterionChecked(task=name, number=number).refused()


def _wait_on_events(feed: BoardFeed, task: str, current: dict[str, Any], found: list[StartCriterion]) -> dict[str, Any]:
    """The edit that makes the task wait for the first of the `found` event criteria, which replace those it waits on.

    A subject is `starpulse.<board>.<alert|deploy|job>.<name>.<event>` or a pull request's `.pr.<n>.merged` and
    `.pr.<n>.checks.<state>`: those whose latest event the log or the pull store answers, so a wait already met releases at
    once. A subject is refused until its alert, deploy or job has posted an event or its pull request is stored, as one that
    reports nothing would hold the task for good, and so is an alert subject no rule of `[board] alert_rules` publishes. The
    task actor wakes a task on events only.
    """
    if not found or not all(each["kind"] == "event" and readable(each["subject"]) for each in found):
        raise NeedsEventSubjects().refused()
    refusals = (
        (feed.alert_rules and unpublished(feed.alert_rules, each["subject"]))
        or never_fires(feed.engine, each["subject"])
        for each in found
    )
    if silent := next(filter(None, refusals), None):
        raise NeverFires(reason=str(silent)).refused()
    finished = set(feed.finished(current["dependencies"]))
    if open_ := [name for name in current["dependencies"] if name not in finished]:
        raise WaitsOnOpen(task=task, waits=open_).refused()
    return {
        "startCriteria": found,
        **({"dependencies": []} if current["dependencies"] else {}),  # finished dependencies gate nothing
    }


def _waiting_on_task(current: dict[str, Any], *, keeps_ask: bool = False) -> dict[str, Any]:
    """The edit a task makes when it parks on a task: its question is moot and its Start Criteria field clears, unless
    `keeps_ask`: the question stays for the task actor to ask again once the task finishes."""
    return ({"startCriteria": []} if current.get("startCriteria") else {}) | (
        {} if keeps_ask else _without_reason(current)
    )


def _awaits_board_fix(feed: BoardFeed, current: dict[str, Any], value: list[str]) -> bool:
    """Whether `current` holds an unanswered question that only the `blocker` tasks `value` names stand in the way of:
    each one fixes a board fault, so the question outlives the wait."""
    stored = current.get("ask")
    if not stored or start_criteria.answer_of(current.get("startCriteria") or [], stored):
        return False
    return all("blocker" in (feed.task(name) or {}).get("labels", ()) for name in value)


def _without_reason(current: dict[str, Any]) -> dict[str, Any]:
    """The edit that empties the stored ask the actor wrote, so a request that leaves the task in that lane for the
    actor to move does not leave a reason the board's question rule reads and refuses."""
    return {"ask": None} if current.get("ask") else {}


def _wait_on_operator(ask: OperatorAsk | None) -> str:
    """The paragraph that asks the task actor to put the task in front of the operator, which displays `ask`."""
    if not ask:
        raise MissingReason().refused()
    return render(ask)


def _ask_key(ask: OperatorAsk) -> tuple[str, tuple[str, ...]]:
    """What an ask asks: its blocker and options, whatever the case or spacing; the account of what happened varies
    between identical asks."""

    def squash(text: str) -> str:
        return " ".join(text.split()).casefold()

    return squash(ask["blocker"]), tuple(squash(option) for option in ask["options"])


def _refused_ask(ask: OperatorAsk, current: dict[str, Any]) -> None:
    """Refuse `ask` when the task may not make it, or when it repeats the ask the task stores and the operator answered
    since, citing the newest answer. An unanswered ask is asked again: an In Progress task holding one left the lane
    unanswered (a redispatch), and the re-park returns it there."""
    if (broken := ask_refusal(ask, {"title": current.get("title")})) is not None:
        field, message = broken
        raise InvalidAsk(field=f"operator.{field}", message=message).refused()
    stored = current.get("ask")
    if not stored or _ask_key(stored) != _ask_key(ask):
        return
    if answered := start_criteria.answer_of(current.get("startCriteria") or [], stored):
        raise AskRepeated(evidence=answered["evidence"]).refused()


def _operators_ask(current: dict[str, Any], ask: OperatorAsk) -> dict[str, Any]:
    """The edit that stores the holder's own ask, which replaces the generic one of a task the actor already parked: a
    park the actor's no-progress park beat, so the operator reads the holder's. The board's rules judge the ask first."""
    _refused_ask(ask, current)
    return {"ask": ask}


def _withdraw_ask(
    feed: BoardFeed,
    task: str,
    agent: dict[str, Any],
    comment: str,
    who: Who,
    read: Callable[[str], Mapping[str, Any] | None],
    edit: Callable[..., Written],
    afresh: Callable[[str], AbstractContextManager[Any]],
    checkpoint: Checkpoint | None,
    base: Mapping[str, Any],
) -> Parked:
    """Withdraw the open ask of the Needs attention `task` its holder `who` raised: one edit drops the ask and its
    unmet `operator_answer` criterion and requests that the task actor move the task back In Progress."""
    if not is_holder(agent, who):
        holder = agent.get("assignee") or "no session"
        why = f"only the session holding {task} withdraws its ask: it is held by {holder}, not by {who.session or 'this writer'}"
        raise AskNotWithdrawn(task=task, why=why).refused()

    def plan(current: dict[str, Any]) -> dict[str, Any]:
        current_base(task, base, current, base)
        stored = current.get("ask")
        if not stored or start_criteria.answer_of(current.get("startCriteria") or [], stored):
            raise AskNotWithdrawn(
                task=task, why="it holds no open ask: none is stored, or the operator answered it"
            ).refused()
        return  {"ask": None, start_criteria.WITHDRAW_ASK: True} | ({"checkpoint": checkpoint} if checkpoint else {})

    said = f"Withdrew its ask: {comment.strip() or 'the question is moot'}"
    if (working := feed.roles.working) is None:
        raise NoParkLane(task=task, reason="operator").refused()
    request = LaneRequest("move", who.created_by, said, working)
    return _lifecycle_edit(feed, task, working, who, said, read, edit, plan, request=request, afresh=afresh)


def _nonblank(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _park_lane(feed: BoardFeed, reason: str) -> str | None:
    """The lane a park for `reason` asks for: where a task waits on a fact, or on the operator."""
    return feed.roles.attention if reason == "operator" else feed.roles.waiting


def _not_parkable(feed: BoardFeed, task: str, state: str) -> Refusal:
    """The refusal for a park that does not reach a task in `state`, with the way on for the lane it is in."""
    way = {
        feed.roles.ready: f"; start it first (`board_start` of {task}), then park it",
        feed.roles.attention: "; the operator's answer returns it to work",
    }
    return NotParkable(task=task, state=state, way=way.get(state, "")).refused()


def park_task(
    task: str,
    reason: str,
    value: Any,
    comment: str,
    who: Who,
    feed: BoardFeed,
    read: Callable[[str], Mapping[str, Any] | None],
    edit: Callable[..., Written],
    *,
    afresh: Callable[[str], AbstractContextManager[Any]] = nullcontext,
    checkpoint: Checkpoint | None = None,
    base: Mapping[str, Any] | None = None,
) -> Parked:
    """Request that the task actor park the In Progress `task` for `reason` (`untilTask`, `until` or `operator`), whose
    wait `value` names.

    The reason picks the request and writes its gate and a comment in one edit, and no lane: `untilTask` adds
    dependencies (a `TASK-N#K` entry also records the criterion needed), `until` writes the Start Criteria field and a
    typed wait request, and `operator` writes a typed ask request holding the question. The task actor
    moves the task to Waiting or Needs attention, and the board's rules judge that move.

    A Review or Needs attention task is parked on a task or an event the same way, as a request. Its holder's own
    `operator` park of a task the actor already put in Needs attention makes the holder's question its
    `## Needs attention` section, in place of the actor's reason. A Ready task waiting
    on tasks and a Waiting task waiting on events are gated by the edit with no request: the open
    dependency is what the task actor moves a Ready one on. A wait on one criterion parks In Progress work only, and an ask the task already records
    with an operator answer is refused, as is a park of an In Progress task by an agent session that does not hold it.

    An `operator` park with no ask (`None`) of a Needs attention task withdraws its open ask (`_withdraw_ask`): only its
    holder may, and the task actor then moves it back In Progress.
    """
    if (agent := held_task(feed, task)) is None:
        raise not_held(feed, task)
    if (refused := holder_refusal(feed, agent, task, who)) is not None:
        raise refused
    roles, state = feed.roles, agent["state"]
    if reason == "operator" and value is None and state == roles.attention:
        return _withdraw_ask(feed, task, agent, comment, who, read, edit, afresh, checkpoint, base or {})
    settles = (roles.ready, roles.review, roles.waiting)
    parkable = {
        "untilTask": (roles.working, roles.attention, *settles),
        "until": (roles.working, roles.attention, roles.review, roles.waiting),
        "operator": (roles.working, *((roles.attention,) if is_holder(agent, who) else ())),
    }[reason]
    if state not in parkable:
        raise _not_parkable(feed, task, state)
    if reason == "untilTask" and state != roles.working and (crit := [n for n in value if "#" in str(n)]):
        raise CriterionWaitLane(criterion=str(crit[0])).refused()
    column = _park_lane(feed, reason)
    if column is None:
        raise NoParkLane(task=task, reason=reason).refused()
    requested, parked = state in (roles.working, roles.attention, roles.review), state == roles.attention
    if reason == "operator":
        asked = _wait_on_operator(value)
    else:
        asked = comment if reason == "untilTask" or not requested else comment or "its start criteria"
    # a task already parked in Needs attention takes the bare question: a request left standing would park it again once
    # the operator returns it to work
    request = None
    if reason == "operator" and not parked:
        # the comment carries the ask, so `_refused_ask` finds where this ask began and an earlier answer is not its own
        request, asked = (
            LaneRequest("ask", who.created_by, asked),
            f"Asked to put this in front of the operator.\n\n{asked}",
        )
    elif requested and (reason == "until" or (reason == "untilTask" and state != roles.working)):
        request, asked = LaneRequest("wait", who.created_by, asked), f"Asked to wait: {asked}"
    elif reason == "untilTask" and state == roles.working:
        # the dependency parks it, so no request moves the task; this one only keeps who asked, for the actor's end
        request = LaneRequest("park", who.created_by, asked)
    plans = {
        "untilTask": lambda current: (
            _wait_on_tasks(feed, task, current, value, state)
            | _waiting_on_task(current, keeps_ask=state == roles.attention and _awaits_board_fix(feed, current, value))
        ),
        "until": lambda current: (
            _without_reason(current)
            | _wait_on_events(feed, task, current, value)
            | (
                {}
                if _holding_milestone(feed, task, current, state)
                else {start_criteria.DROP_WAITS: [start_criteria.MILESTONE]}
            )
        ),
        "operator": lambda current: _operators_ask(current, value),
    }

    def parked_edit(current: dict[str, Any]) -> dict[str, Any]:
        current_base(task, base or {}, current, base or {})
        return plans[reason](current) | ({"checkpoint": checkpoint} if checkpoint else {})

    def waits() -> Mapping[str, list[str]]:
        if reason == "untilTask":
            return dict(zip(("tasks", "needs"), _named_waits(value), strict=True))
        return {"events": [each["subject"] for each in value]} if reason == "until" else {}

    return _lifecycle_edit(
        feed, task, column, who, asked, read, edit, parked_edit, request=request, afresh=afresh, waits=waits
    )
