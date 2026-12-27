"""Park a task for a typed reason as a request the task actor carries out."""

import logging
from collections.abc import Callable, Iterable, Mapping
from contextlib import AbstractContextManager, nullcontext
from typing import TYPE_CHECKING, Any

from starpulse.actor.model.derivation import no_progress_ask
from starpulse.board.model import start_criteria
from starpulse.board.model.acceptance import open_sign_off
from starpulse.board.model.board_feed import BoardFeed
from starpulse.board.model.judge import ask_refusal
from starpulse.board.model.writes import LaneRequest, Written, awaiting, requesting
from starpulse.bridge.subjects.alert_rules import unpublished
from starpulse.bridge.subjects.last_event import never_fires, readable
from starpulse.contracts.api.dto.errors import (
    AlreadyDone,
    Archived,
    AskNotWithdrawn,
    AskRepeated,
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
    NotParkable,
    OwnPullMerge,
    Refusal,
    SelfWait,
    UnknownDependency,
    WaitCycle,
)
from starpulse.contracts.api.dto.results import Parked
from starpulse.contracts.pulls.pull_urls import pull_at
from starpulse.contracts.tasks.operator_ask import OperatorAsk, render
from starpulse.contracts.tasks.task_events import StartCriterion
from starpulse.machine_engine.model.state_roles import ATTENTION, READY, REVIEW, WAITING, WORKING
from starpulse.views.application.commands.guard import (
    Who,
    held_fields,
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
    # `plan` builds whole fields, so it draws them from the record as it is now
    with feed.recording_of(task), afresh(task):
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
    """The part of a new wait that drops the milestone wait `task` is past; one that still blocks it stays beside it. A
    Waiting task's does, and a Needs attention one's while the milestone has another unfinished task, as an unmet wait
    can send a task there."""
    held = start_criteria.waits(current.get("startCriteria") or [])
    milestone = next((each["subject"] for each in held if each["kind"] == start_criteria.MILESTONE), None)
    roles = feed.roles
    drops = {start_criteria.DROP_WAITS: [start_criteria.MILESTONE]}
    if milestone is None:
        return drops
    if state == roles.meant(WAITING):
        return {}
    unfinished = state == roles.meant(ATTENTION) and any(
        other["milestone"].casefold() == milestone.casefold()
        and other["id"].casefold() != task.casefold()
        and other["state"] not in (roles.resting_end, roles.final)
        for other in feed.open_tasks(("milestone",))
    )
    return {} if unfinished else drops


def _named_waits(ids: list[str]) -> tuple[list[str], list[str]]:
    """The tasks `ids` names, and those of its ids that name one criterion (`TASK-N#K`)."""
    named = list(dict.fromkeys(name.strip() for name in ids))
    return list(dict.fromkeys(name.partition("#")[0] for name in named)), [name for name in named if "#" in name]


def _closed(feed: BoardFeed, name: str, done: str) -> Refusal | None:
    if feed.is_done(name):
        return AlreadyDone(task=name, consequence=done).refused()
    if held_fields(feed, name) is not None:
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
        held = feed.held_fields(route[-1])
        for name in () if held is None or held["archived"] else held["dependencies"]:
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


def _open_criterion(feed: BoardFeed, need: str) -> None:
    """Refuse the dependency need `TASK-N#K` unless the task has a criterion K that is not yet checked."""
    name, _, number = need.partition("#")
    criteria = (feed.task(name, lean=True) or {}).get("criteria", [])
    ticks = {criterion["n"]: criterion["checked"] for criterion in criteria}
    if not (number.isascii() and number.isdigit() and int(number) in ticks):
        raise NoCriterion(task=name, number=number, numbers=sorted(ticks)).refused()
    if ticks[int(number)]:
        raise CriterionChecked(task=name, number=number).refused()


def _refuse_own_merge(feed: BoardFeed, task: str, found: list[StartCriterion]) -> None:
    """Refuse a wait among `found` on the merge of a pull request that is the work of `task`."""
    merges = {int(parts[3]) for each in found if (parts := each["subject"].split("."))[2::2] == ["pr", "merged"]}
    if not merges:
        return
    criteria = (feed.task(task, lean=True) or {}).get("criteria", [])
    own = {page.number for url in feed.work_pulls(task, criteria) if (page := pull_at(feed.changes, url))}
    if mine := sorted(merges & own):
        raise OwnPullMerge(task=task, number=mine[0]).refused()


def _wait_on_events(feed: BoardFeed, task: str, found: list[StartCriterion]) -> dict[str, Any]:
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
    _refuse_own_merge(feed, task, found)
    return {"startCriteria": found}


def _waiting_on_task(current: dict[str, Any], *, blocked: bool, keeps_ask: bool = False) -> dict[str, Any]:
    """The edit a task makes when it parks on a task: its question is moot, unless `keeps_ask`, which leaves it for the
    task actor to judge, and the event waits it is past clear. A `blocked` task, one in Waiting, is past none: they stay
    beside the new wait."""
    return ({"startCriteria": []} if current.get("startCriteria") and not blocked else {}) | (
        {} if keeps_ask else _without_reason(current)
    )


def _outlives_wait(feed: BoardFeed, current: dict[str, Any], value: list[str]) -> bool:
    """Whether the unanswered question of the Needs attention task `current` stays stored through a wait on the tasks
    `value` names. A session's or the operator's does, and so does the actor's own on a holder that made no progress,
    whose mark tells the actor it may drop it. Another of the actor's does only when every task named is a `blocker`,
    which fixes a board fault."""
    stored = current.get("ask")
    if not stored or start_criteria.answer_of(current.get("startCriteria") or [], stored):
        return False
    if not current.get("stuck") or no_progress_ask(current):
        return True
    return all("blocker" in (feed.task(name, lean=True) or {}).get("labels", ()) for name in value)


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
    criteria = current.get("acceptanceCriteria") or []
    if "signOff" in ask and not open_sign_off(criteria, ask["signOff"]):
        numbers = ", ".join(str(item["n"]) for item in criteria if open_sign_off(criteria, item["n"])) or "none"
        message = f"criterion {ask['signOff']} is no open sign-off criterion of the task: its open ones are {numbers}"
        raise InvalidAsk(field="operator.signOff", message=message).refused()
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
    task_row: dict[str, Any],
    comment: str,
    who: Who,
    read: Callable[[str], Mapping[str, Any] | None],
    edit: Callable[..., Written],
    afresh: Callable[[str], AbstractContextManager[Any]],
) -> Parked:
    """Withdraw the open ask of the Needs attention `task` its holder `who` raised: one edit drops the ask and its
    unmet `operator_answer` criterion and requests that the task actor move the task back In Progress."""
    if not is_holder(task_row, who):
        holder = task_row.get("assignee") or "no session"
        why = f"only the session holding {task} withdraws its ask: it is held by {holder}, not by {who.session or 'this writer'}"
        raise AskNotWithdrawn(task=task, why=why).refused()

    def plan(current: dict[str, Any]) -> dict[str, Any]:
        stored = current.get("ask")
        if not stored or start_criteria.answer_of(current.get("startCriteria") or [], stored):
            raise AskNotWithdrawn(
                task=task, why="it holds no open ask: none is stored, or the operator answered it"
            ).refused()
        return {"ask": None, start_criteria.WITHDRAW_ASK: True}

    said = f"Session {who.session} withdrew its ask: {comment.strip() or 'the question is moot'}"
    if (working := feed.roles.meant(WORKING)) is None:
        raise NoParkLane(task=task, reason="operator").refused()
    request = LaneRequest("move", who.created_by, said, working)
    return _lifecycle_edit(feed, task, working, who, said, read, edit, plan, request=request, afresh=afresh)


def _nonblank(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _park_lane(feed: BoardFeed, reason: str) -> str | None:
    """The lane a park for `reason` asks for: where a task waits on a fact, or on the operator."""
    return feed.roles.meant(ATTENTION) if reason == "operator" else feed.roles.meant(WAITING)


def _not_parkable(feed: BoardFeed, task: str, state: str) -> Refusal:
    """The refusal for a park that does not reach a task in `state`, with the way on for the lane it is in."""
    way = {
        feed.roles.meant(READY): f"; start it first (`board_start` of {task}), then park it",
        feed.roles.meant(ATTENTION): "; the operator's answer returns it to work",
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
    if (task_row := held_fields(feed, task)) is None:
        raise not_held(feed, task)
    if (refused := holder_refusal(feed, task_row, task, who)) is not None:
        raise refused
    roles, state = feed.roles, task_row["state"]
    if reason == "operator" and value is None and state == roles.meant(ATTENTION):
        return _withdraw_ask(feed, task, task_row, comment, who, read, edit, afresh)
    settles = (roles.meant(READY), roles.meant(REVIEW), roles.meant(WAITING))
    parkable = {
        "untilTask": (roles.meant(WORKING), roles.meant(ATTENTION), *settles),
        "until": (roles.meant(WORKING), roles.meant(ATTENTION), roles.meant(REVIEW), roles.meant(WAITING)),
        "operator": (roles.meant(WORKING), *((roles.meant(ATTENTION),) if is_holder(task_row, who) else ())),
    }[reason]
    if state not in parkable:
        raise _not_parkable(feed, task, state)
    if reason == "untilTask" and state != roles.meant(WORKING) and (crit := [n for n in value if "#" in str(n)]):
        raise CriterionWaitLane(criterion=str(crit[0])).refused()
    column = _park_lane(feed, reason)
    if column is None:
        raise NoParkLane(task=task, reason=reason).refused()
    requested, parked = (
        state in (roles.meant(WORKING), roles.meant(ATTENTION), roles.meant(REVIEW)),
        state == roles.meant(ATTENTION),
    )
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
    elif requested and (reason == "until" or (reason == "untilTask" and state != roles.meant(WORKING))):
        request, asked = LaneRequest("wait", who.created_by, asked), f"Asked to wait: {asked}"
    elif reason == "untilTask" and state == roles.meant(WORKING):
        # the dependency parks it, so no request moves the task; this one only keeps who asked, for the actor's end
        request = LaneRequest("park", who.created_by, asked)
    plans = {
        "untilTask": lambda current: (
            _wait_on_tasks(feed, task, current, value, state)
            | _waiting_on_task(
                current,
                blocked=state == roles.meant(WAITING),
                keeps_ask=state == roles.meant(ATTENTION) and _outlives_wait(feed, current, value),
            )
        ),
        "until": lambda current: (
            _without_reason(current) | _wait_on_events(feed, task, value) | _past_milestone(feed, task, current, state)
        ),
        "operator": lambda current: _operators_ask(current, value),
    }

    def waits() -> Mapping[str, list[str]]:
        if reason == "untilTask":
            return dict(zip(("tasks", "needs"), _named_waits(value), strict=True))
        return {"events": [each["subject"] for each in value]} if reason == "until" else {}

    return _lifecycle_edit(
        feed, task, column, who, asked, read, edit, plans[reason], request=request, afresh=afresh, waits=waits
    )
