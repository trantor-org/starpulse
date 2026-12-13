"""Park a task for a typed reason as a request the task actor carries out."""

import logging
from collections.abc import Callable, Iterable
from contextlib import AbstractContextManager, nullcontext
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from starpulse.board.model import criteria
from starpulse.board.model.ask_rules import refusal as ask_refusal
from starpulse.board.model.board_feed import BoardFeed
from starpulse.board.model.seam import (
    LaneRequest,
    TaskEditor,
    TaskReader,
    requesting,
)
from starpulse.bridge.alert_rules import unpublished
from starpulse.bridge.last_event import never_fires, readable
from starpulse.contracts.api.dto.errors import Refusal, refusal
from starpulse.contracts.api.dto.results import Parked
from starpulse.contracts.operator_ask import ASK, OperatorAsk, render
from starpulse.contracts.operator_ask import from_text as ask_fields
from starpulse.contracts.task_events import StartCriterion
from starpulse.views.application.commands.guard import (
    EDIT_LOCK,
    Who,
    held_task,
    holder_refusal,
    is_holder,
    not_held,
    record_written,
    taken,
)
from starpulse.views.application.commands.moves import column_status

if TYPE_CHECKING:  # annotation only: a runtime import would put the scheduler in the Delivery worker's import closure
    pass

logger = logging.getLogger(__name__)


def _lifecycle_edit(
    feed: BoardFeed,
    task: str,
    column: str,
    who: Who,
    comment: str,
    read: TaskReader,
    edit: TaskEditor,
    plan: Callable[[dict[str, Any]], dict[str, Any]],
    *,
    moves: bool = True,
    request: LaneRequest | None = None,
    afresh: Callable[[str], AbstractContextManager[Any]] = nullcontext,
) -> Parked:
    """Move `task` to `column` in one `edit` of the fields `plan` draws from its current record, as `who`.

    With `moves` false the edit writes no lane: it is a request, and `column` is the lane the task actor is asked for.
    The `request` an edit makes is recorded with it as one typed event.

    The board's rules judge the record the edit makes, so a refusal raises their reason and skill with nothing written;
    a `plan` that refuses raises its own. An edit the board accepts that leaves the task out of `column` is a 409
    naming the lane it is in, so no caller reports a move that did not happen.
    """
    with EDIT_LOCK, afresh(task):  # `plan` builds whole fields, so it draws them from the record as it is now
        if (current := read(task)) is None:
            raise refusal(404, {"error": f"{task} has no record to read"})
        changes = {**({"status": column_status(column)} if moves else {}), **plan(current)}
        with requesting(request) if request else nullcontext():
            written = record_written(feed, task, who, lambda: edit(task, changes, comment, actor=who.actor))
        if (
            moves
            and written.ok
            and (after := read(task)) is not None
            and feed.roles.key_of(after.get("status")) != column
        ):
            still = f"{task} is still {after.get('status')}: the board accepted the write to {changes['status']} "
            raise refusal(409, {"error": f"{still}but did not move it"})
    taken(written)
    return Parked(task=task, to=column)


def _wait_on_tasks(feed: BoardFeed, task: str, current: dict[str, Any], ids: Any) -> dict[str, Any]:
    """The edit that makes the task wait on the tasks `ids` names, kept after the dependencies it has.

    An id `TASK-N#K` waits on the task for its criterion K alone: the edit records that need beside the dependency,
    and the task actor releases the dependent once the criterion is checked, whatever the task still has open."""
    if not (isinstance(ids, list) and ids and all(isinstance(name, str) and name.strip() for name in ids)):
        shape = '{"changes": {"dependencies": ["TASK-N"]}}'
        raise refusal(400, {"error": f"a park on tasks needs a non-empty list of task ids: {shape}"})
    named = list(dict.fromkeys(name.strip() for name in ids))
    waits = list(dict.fromkeys(name.partition("#")[0] for name in named))
    for name in waits:
        if name.casefold() == task.casefold():
            raise refusal(409, {"error": f"{task} cannot wait on itself"})
        if refused := _closed(feed, name, "there is nothing to wait for"):
            raise refused
        if route := _route_to(feed, name, task):
            chain = " -> ".join([task, *route])
            raise refusal(409, {"error": f"{task} cannot wait on {name}: it closes a cycle {chain}"})
    needs = [name for name in named if "#" in name]
    for need in needs:
        _open_criterion(feed, need)
    return {
        "dependencies": list(dict.fromkeys([*current["dependencies"], *waits])),
        **({"dependencyNeeds": list(dict.fromkeys([*current.get("dependencyNeeds", []), *needs]))} if needs else {}),
    }


def _closed(feed: BoardFeed, name: str, done: str) -> Refusal | None:
    if feed.is_done(name):
        return refusal(409, {"error": f"{name} is already Done: {done}"})
    if held_task(feed, name) is not None:
        return None
    if feed.is_archived(name):
        return refusal(409, {"error": f"{name} is archived, so it never reaches Done"})
    return not_held(feed, name)


def _route_to(feed: BoardFeed, start: str, target: str) -> list[str] | None:
    """The chain of task ids from `start` through the dependencies each open task names to `target`, or None."""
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
        return refusal(422, {"error": f"depends on {', '.join(unknown)}, which no task answers to"})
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
            only = "only a Ready, Waiting or started task can be blocked"
            return refusal(409, {"error": f"{name} is {agent['state']}: {only}"})
        for dependency in dependencies:
            if route := _route_to(feed, dependency, name):
                chain = " -> ".join(["the new task", *route, "the new task"])
                return refusal(409, {"error": f"the new task cannot block {name}: it closes a cycle {chain}"})
    return None


def block_tasks(
    feed: BoardFeed, task: str, blocks: list[str], who: Who, read: TaskReader, edit: TaskEditor
) -> dict[str, str]:
    """Add `task` to the dependencies of each task `blocks` names, after the ones it has: the error of each write the
    board refused, by task.

    A Ready task moves to Waiting in the same write, as the board's rules require of an open dependency; any other gets
    the write `park --until-task` makes, so the task actor moves a started one to Waiting."""
    column = feed.roles.waiting or ""
    unblocked = {}

    def plan(current: dict[str, Any]) -> dict[str, Any]:
        return {"dependencies": list(dict.fromkeys([*current["dependencies"], task]))} | _waiting_on_task(current)

    for name in dict.fromkeys(blocks):
        ready = bool(column) and (held_task(feed, name) or {}).get("state") == feed.roles.ready
        try:
            _lifecycle_edit(feed, name, column, who, f"{task} blocks this task", read, edit, plan, moves=ready)
        except Refusal as refused:
            unblocked[name] = refused.model.error
    return unblocked


def _open_criterion(feed: BoardFeed, need: str) -> None:
    """Refuse the dependency need `TASK-N#K` unless the task has a criterion K that is not yet checked."""
    name, _, number = need.partition("#")
    criteria = (feed.task(name) or {}).get("criteria", [])
    if not (number.isascii() and number.isdigit() and 0 < int(number) <= len(criteria)):
        raise refusal(409, {"error": f"{name} has no criterion #{number} to wait for"})
    if criteria[int(number) - 1]["checked"]:
        checked = f"{name} criterion #{number} is already checked"
        raise refusal(409, {"error": f"{checked}: there is nothing to wait for"})


def _wait_on_events(feed: BoardFeed, task: str, current: dict[str, Any], found: list[StartCriterion]) -> dict[str, Any]:
    """The edit that makes the task wait for the first of the `found` event criteria, which replace those it waits on.

    A subject is `starpulse.<board>.<alert|deploy|job>.<name>.<event>`: the three whose latest event the log answers, so a
    wait already met releases at once. A subject is refused until its alert, deploy or job has posted an event, as one that
    reports nothing would hold the task for good, and so is an alert subject no rule of `[board] alert_rules` publishes. The
    task actor wakes a task on events only.
    """
    if not found or not all(each["kind"] == "event" and readable(each["subject"]) for each in found):
        shape = (
            "until needs a non-empty list of event subjects an alert, a deploy or a job emits, as in "
            "`--until starpulse.<board>.deploy.web.applied`; a task wakes on events only, so a data condition "
            "(a prom query, a date) needs an alert rule that emits one; to wait on a task use "
            "`--until-task TASK-N`, and use `--operator` only for a question the operator must answer"
        )
        raise refusal(400, {"error": shape})
    refusals = (
        (feed.alert_rules and unpublished(feed.alert_rules, each["subject"]))
        or never_fires(feed.engine, each["subject"])
        for each in found
    )
    if silent := next(filter(None, refusals), None):
        raise refusal(409, {"error": silent})
    if open_ := [name for name in current["dependencies"] if not feed.is_done(name)]:
        waits = f"{task} already waits on {', '.join(open_)}"
        raise refusal(409, {"error": f"{waits}; a task is gated by one reason, never both"})
    return {
        "startCriteria": found,
        **({"dependencies": []} if current["dependencies"] else {}),  # Done dependencies gate nothing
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
    if not stored or criteria.answer_of(current.get("startCriteria") or [], render(stored)):
        return False
    return all("blocker" in (feed.task(name) or {}).get("labels", ()) for name in value)


def _without_reason(current: dict[str, Any]) -> dict[str, Any]:
    """The edit that empties the stored ask the actor wrote, so a request that leaves the task in that lane for the
    actor to move does not leave a reason the board's question rule reads and refuses."""
    return {"needsAttention": "", "ask": None} if str(current.get("needsAttention") or "").strip() else {}


def _wait_on_operator(reason: Any) -> tuple[str, OperatorAsk]:
    """The question that asks the task actor to put the task in front of the operator, and the four-field ask `reason` is;
    one outside the ask's shape is refused naming the field it lacks."""
    if not _nonblank(reason):
        raise refusal(400, {"error": "operator needs the reason, in text, that only the operator can clear"})
    try:
        ask = ASK.validate_python(ask_fields(reason))
    except ValidationError as error:
        fault = error.errors()[0]
        where = ".".join(["operator", *(str(part) for part in fault["loc"])])
        raise refusal(
            400, {"error": f"invalid request: {where}: {fault['msg']}", "schema": ASK.json_schema()}
        ) from error
    text = render(ask)
    return text, ask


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
    if (broken := ask_refusal(ask, current)) is not None:
        raise refusal(
            400,
            {"error": f"invalid request: operator.{broken.field}: {broken.message}"},
        )
    stored = current.get("ask")
    if not stored or _ask_key(stored) != _ask_key(ask):
        return
    if answered := criteria.answer_of(current.get("startCriteria") or [], render(stored)):
        raise refusal(
            409, {"error": f"this ask is already recorded on the task; act on its answer: {answered['evidence']}"}
        )


def _operators_ask(current: dict[str, Any], ask: OperatorAsk) -> dict[str, Any]:
    """The edit that stores the holder's own ask, which replaces the generic one of a task the actor already parked: a
    park the actor's no-progress park beat, so the operator reads the holder's. The board's rules judge the ask first."""
    _refused_ask(ask, current)
    return {"ask": ask}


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
    only = "only an In Progress task can be parked (one waiting on a task or an event settles in Waiting)"
    return refusal(409, {"error": f"{only}: {task} is {state}{way.get(state, '')}"})


def park_task(
    task: str,
    reason: str,
    value: Any,
    comment: str,
    who: Who,
    feed: BoardFeed,
    read: TaskReader,
    edit: TaskEditor,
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
    on tasks and a Waiting task waiting on events are gated by the edit with no request, and the park itself moves a
    Ready one to Waiting. A wait on one criterion parks In Progress work only, and an ask the task already records
    with an operator answer is refused, as is a park of an In Progress task by an agent session that does not hold it.
    """
    if (agent := held_task(feed, task)) is None:
        raise not_held(feed, task)
    if (refused := holder_refusal(feed, agent, task, who)) is not None:
        raise refused
    roles, state = feed.roles, agent["state"]
    settles = (roles.ready, roles.review, roles.waiting)
    parkable = {
        "untilTask": (roles.working, roles.attention, *settles),
        "until": (roles.working, roles.attention, roles.review, roles.waiting),
        "operator": (roles.working, *((roles.attention,) if is_holder(agent, who) else ())),
    }[reason]
    if state not in parkable:
        raise _not_parkable(feed, task, state)
    if reason == "untilTask" and state != roles.working and (crit := [n for n in value if "#" in str(n)]):
        raise refusal(
            409, {"error": f"a criterion wait ({crit[0]}) parks In Progress work only; wait on the whole task"}
        )
    column = _park_lane(feed, reason)
    if column is None:
        raise refusal(409, {"error": f"this board's machine has no lane to park {task} in for {reason}"})
    requested, parked = state in (roles.working, roles.attention, roles.review), state == roles.attention
    ask: OperatorAsk | None = None
    if reason == "operator":
        asked, ask = _wait_on_operator(value)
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
    elif reason == "until" and requested:
        request, asked = LaneRequest("wait", who.created_by, asked), f"Asked to wait: {asked}"
    plans = {
        "untilTask": lambda current: (
            _wait_on_tasks(feed, task, current, value)
            | _waiting_on_task(current, keeps_ask=state == roles.attention and _awaits_board_fix(feed, current, value))
        ),
        "until": lambda current: _without_reason(current) | _wait_on_events(feed, task, current, value),
        "operator": lambda current: _operators_ask(current, ask),
    }
    moves = state == roles.ready
    return _lifecycle_edit(
        feed, task, column, who, asked, read, edit, plans[reason], moves=moves, request=request, afresh=afresh
    )
