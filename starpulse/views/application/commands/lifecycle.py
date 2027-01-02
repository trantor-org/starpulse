"""Park a task for a typed reason as a request the task actor carries out."""

from collections.abc import Callable, Iterable, Mapping
from functools import partial
from typing import Any

from starpulse.board.model.board_feed import BoardFeed
from starpulse.board.model.writes import Written, awaiting, parking
from starpulse.bridge.subjects.alert_rules import published
from starpulse.contracts.api.dto.errors import (
    AskNotWithdrawn,
    AskRepeated,
    CriterionWaitLane,
    HeldByAnother,
    InvalidAsk,
    MissingReason,
    NeedsEventSubjects,
    NeedsTaskIds,
    NoParkLane,
    NotParkable,
    OwnPullMerge,
    Refusal,
    SelfWait,
    UnknownDependency,
    UnknownRelatedTask,
)
from starpulse.contracts.api.dto.results import Parked
from starpulse.contracts.api.dto.task.relations import RELATION_FIELDS
from starpulse.contracts.tasks.operator_ask import render
from starpulse.contracts.values.state_values import Role
from starpulse.machine_engine.model.state_roles import ATTENTION, READY, REVIEW, WAITING, WORKING
from starpulse.views.application.commands.guard import (
    AGENT,
    Who,
    not_held,
    record_written,
    taken,
    writer_wait_refusal,
)

_PARK_REFUSALS: Mapping[str, type] = {
    "ask_not_withdrawn": AskNotWithdrawn,
    "ask_repeated": AskRepeated,
    "criterion_wait_lane": CriterionWaitLane,
    "missing_reason": MissingReason,
    "needs_event_subjects": NeedsEventSubjects,
    "needs_task_ids": NeedsTaskIds,
    "no_park_lane": NoParkLane,
    "own_pull_merge": OwnPullMerge,
    "self_wait": SelfWait,
}


def dependency_refusal(feed: BoardFeed, names: Iterable[str]) -> Refusal | None:
    """The 422 for a task that would wait on a task nothing answers to, naming each such key, or None: a dependency is a
    row naming a task, archived or not."""
    if unknown := [name for name in dict.fromkeys(names) if not any(feed.locate(name)[1:3])]:
        return UnknownDependency(tasks=unknown).refused()
    return None


def relation_refusal(feed: BoardFeed, task: str, fields: Mapping[str, Any]) -> Refusal | None:
    """The 422 for an edit of `task` whose relation `fields` name itself or no task, or None."""
    own = feed.locate(task)[0]
    named = (value for field in RELATION_FIELDS.values() if (value := fields.get(field)))
    if unknown := [name for name in named if (found := feed.locate(name))[0] == own or not any(found[1:3])]:
        return UnknownRelatedTask(tasks=unknown).refused()
    return None


def _park_refusal(feed: BoardFeed, task: str, answer: dict[str, Any]) -> Refusal:
    """The refusal of the park of `task` that the store's writer names in `answer`."""
    named = {name: value for name, value in answer.items() if name != "refused"}
    match answer["refused"]:
        case "not_held":
            return not_held(feed, task)
        case "held_by_another":
            return HeldByAnother(**named).refused()
        case "not_parkable":
            return _not_parkable(feed, task, named["state"])
        case "invalid_ask":
            return InvalidAsk(**named).refused()
        case code if code in _PARK_REFUSALS:
            return _PARK_REFUSALS[code](**named).refused()
    return writer_wait_refusal(answer)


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
    edit: Callable[..., Written],
    *,
    parked: Callable[[Mapping[str, Any]], None] = lambda _: None,
) -> Parked:
    """Request that the task actor park the In Progress `task` for `reason` (`untilTask`, `until` or `operator`), whose
    wait `value` names.

    Nothing of the task is read here: the writer judges the park and plans what it writes over the task as it stands.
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

    An `operator` park with no ask (`None`) of a Needs attention task withdraws its open ask: only its holder may, and
    the task actor then moves it back In Progress. `parked` is told what the task was before the write.
    """
    roles = feed.roles
    roles_of = {
        Role.READY: READY,
        Role.REVIEW: REVIEW,
        Role.WAITING: WAITING,
        Role.ATTENTION: ATTENTION,
        Role.WORKING: WORKING,
    }
    park = {
        "reason": reason,
        "value": value,
        "comment": comment,
        "rendered": render(value) if reason == "operator" and value else "",
        "agent": who.actor == AGENT,
        "session": who.session or "",
        "by": who.created_by,
        "lanes": {name: roles.meant(role) for name, role in roles_of.items()} | {"resting": roles.resting_end},
        "alerts": published(feed.alert_rules) if feed.alert_rules else None,
        "board_name": feed.board_name,
    }
    refusal = partial(_park_refusal, feed, task)
    with feed.recording_of(task), parking(park), awaiting({}, refusal):
        written = record_written(feed, task, who, lambda: edit(task, {}, "", actor=who.actor))
    taken(written)
    if written.parked:
        parked(written.parked)
    # only a withdrawn ask names the lane it asks for
    column = ((written.parked or {}).get("requested") or {}).get("lane")
    return Parked(task=task, to=column or roles.meant(ATTENTION if reason == "operator" else WAITING) or "")
