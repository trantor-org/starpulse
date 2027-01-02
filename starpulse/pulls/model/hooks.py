"""The hook points a task's Events raise and the bindings a hook point matches."""

from collections.abc import Mapping, Sequence
from typing import Any, NamedTuple

from starpulse.contracts.tasks.events import TaskFields
from starpulse.contracts.tasks.operator_ask import OperatorAsk
from starpulse.machine_engine.model.state_roles import StateRoles

__all__ = [
    "BOARD",
    "TEARDOWN",
    "Edges",
    "Said",
    "changes_raised",
    "edges_of",
    "matches",
    "task_hooks",
    "transition",
]

BOARD = "board"
#: The Task changes raised with no field of that name: `task_hooks` raises each from its Event, `TEARDOWN` and
#: `session_due`, which the task actor raises itself, aside.
_RAISED = (
    "created",
    "archived",
    "assignee",
    "frozen",
    "failed_action",
    "comments",
    "label_added",
    "teardown",
    "waiting",
    "over_norm",
    "session_due",
    "checkResults",
)
#: Raised once for each end of a task, when it has ended and no session of it is working, whichever comes second.
TEARDOWN = {"point": "task_change", "field": "teardown", "value": True}
#: The events of each edge of a machine, by (from, to).
Edges = Mapping[tuple[str, str], Sequence[str]]
#: The Task's criteria fields a policy may name. A criterion Event changes the first; no write raises the second.
_CRITERIA = ("acceptanceCriteria", "definitionOfDone")


class Said(NamedTuple):
    """What a policy's board move writes with it: the comment, the ask of a move into the attention state, and the kind
    of the failed action the moment reports."""

    comment: str = ""
    ask: OperatorAsk | None = None
    failed: str = ""


def edges_of(machine: Mapping[str, Any]) -> Edges:
    edges: dict[tuple[str, str], list[str]] = {}
    for each in machine.get("transitions", ()):
        edges.setdefault((each["source"], each["target"]), []).append(each["event"])
    return edges


def transition(machine: str, event: str | None, source: str | None, target: str) -> dict[str, Any]:
    named = {"event": event} if event else {}
    return {"point": "transition", "machine": machine, **named, "from": source, "to": target}


def _task_change(field: str, value: Any) -> dict[str, Any]:
    return {"point": "task_change", "field": field, "value": value}


def _move(edges: Edges, source: str, target: str, event: str | None = None) -> dict[str, Any]:
    """A lane move's hook point; with no `event` it names the edge's, when the edge has one only."""
    events = edges.get((source, target), ())
    return transition(BOARD, event or (events[0] if len(events) == 1 else None), source, target)


def unwaiting_hooks(edges: Edges, source: str, target: str) -> list[dict[str, Any]]:
    """The hook points a task raises as it leaves the waiting state `source` for `target`."""
    return [_move(edges, source, target), _task_change("waiting", False)]


def changes_raised(names: Mapping[str, str]) -> frozenset[str]:
    """Every `field` a Task change hook point can be raised for, `names` as `task_hooks` takes it. A write of `state` is
    a lane move, raised as a Transition."""
    written = (names.get(field, field) for field in TaskFields.__annotations__ if field != "state")
    return frozenset((*written, *_RAISED, *_CRITERIA))


def task_hooks(
    kind: str,
    payload: Mapping[str, Any],
    before: Mapping[str, Any],
    after: Mapping[str, Any],
    edges: Edges,
    roles: StateRoles,
    names: Mapping[str, str],
) -> list[dict[str, Any]]:
    """The hook points the task Event `kind` raises, `before` and `after` the task's row around it and `names` a row
    field's name as a writer writes it. A lane move is a Transition; so are a creation, an archive and a restore where
    the machine has that edge. A move into or out of the waiting state is also the Task change `waiting`, true or false.
    Everything else is a Task change."""
    #: The state that archives a task, on a machine whose final state is not where its work is done.
    shelf = roles.final if roles.final != roles.done else None

    key = roles.keyed

    def crossing(source: str | None, target: str | None, field: str, value: bool) -> dict[str, Any]:
        if source and target and (source, target) in edges:
            return _move(edges, source, target)
        return _task_change(field, value)

    match kind:
        case "TaskCreated":
            return [crossing(roles.initial, key(after["state"]), "created", True)]
        case "Transitioned":
            source, target = key(payload["from"]), key(payload["to"])
            moved = [_move(edges, source, target, payload.get("event"))]
            if roles.waiting and roles.waiting in (source, target):
                moved.append(_task_change("waiting", target == roles.waiting))
            return moved
        case "Archived":
            held = key(before["state"])
            return [crossing(key(before["previous"]) if held == shelf else held, shelf, "archived", True)]
        case "Rehydrated":
            return [crossing(shelf, key(after["state"]), "archived", False)]
        case "FieldsEdited":
            changes = payload["changes"].items()
            edited = [_task_change(names.get(field, field), value) for field, value in changes if field != "state"]
            return edited + [_task_change("label_added", label) for label in payload.get("labelsAdded", ())]
        case "CriterionAdded":
            return [_task_change(_CRITERIA[0], payload["text"])]
        case "CriterionChecked":
            return [_task_change(_CRITERIA[0], payload["checked"])]
        case "Claimed" | "Released":
            return [_task_change("assignee", payload.get("assignee", ""))]
        case "TaskFrozen":
            return [_task_change("frozen", dict(payload))]
        case "TaskUnfrozen":
            return [_task_change("frozen", None)]
        case "ActionFailed":  # a policy action's run of the task failed
            return [_task_change("failed_action", payload["kind"])]
        case "CommentAdded":
            return [_task_change("comments", payload["text"])]
        case "CheckResultRecorded":  # no task Event: a policy command's result was kept
            return [_task_change("checkResults", payload["name"])]
        case "OverNorm":  # no task Event: the spend of a running task first passed its norm's flag ratio
            return [_task_change("over_norm", True)]
    return []


def matches(declared: Mapping[str, Any], raised: Mapping[str, Any]) -> bool:
    """Whether the hook point `raised` has everything the binding's hook `declared` names."""
    return all(name in raised and raised[name] == value for name, value in declared.items())
