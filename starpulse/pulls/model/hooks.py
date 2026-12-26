"""The hook points a task's Events raise, the bindings a hook point matches and whether their conditions hold."""

import re
from collections.abc import Mapping, Sequence
from typing import Any

from starpulse.machine_engine.model.state_roles import StateRoles

__all__ = ["BOARD", "Edges", "edges_of", "holds", "matches", "task_hooks", "transition"]

BOARD = "board"
#: The events of each edge of a machine, by (from, to).
Edges = Mapping[tuple[str, str], Sequence[str]]
#: A criterion Event's kind as the task field it changes.
_CRITERIA = {"ac": "acceptanceCriteria", "dod": "definitionOfDone"}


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
    the machine has that edge. Everything else is a Task change."""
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
            return [_move(edges, key(payload["from"]), key(payload["to"]), payload.get("event"))]
        case "Archived":
            held = key(before["state"])
            return [crossing(key(before["previous"]) if held == shelf else held, shelf, "archived", True)]
        case "Rehydrated":
            return [crossing(shelf, key(after["state"]), "archived", False)]
        case "FieldsEdited":
            changes = payload["changes"].items()
            return [_task_change(names.get(field, field), value) for field, value in changes if field != "state"]
        case "CriterionAdded":
            return [_task_change(_CRITERIA[payload["kind"]], payload["text"])]
        case "CriterionChecked":
            return [_task_change(_CRITERIA[payload["kind"]], payload["checked"])]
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
    return []


def matches(declared: Mapping[str, Any], raised: Mapping[str, Any]) -> bool:
    """Whether the hook point `raised` has everything the binding's hook `declared` names."""
    return all(name in raised and raised[name] == value for name, value in declared.items())


def _meets(held: Any, op: str, value: Any) -> bool:
    match op:
        case "is":
            return held == value
        case "is_not":
            return held != value
        case "in":
            return isinstance(value, list) and held in value
        case "has":
            return isinstance(held, list) and value in held
        case "all_match":
            items = held if isinstance(held, list) else []
            return bool(items) and all(isinstance(each, str) and re.search(value, each) for each in items)
    return (held not in (None, "", [], {})) == (op == "set")


def holds(clauses: Sequence[Mapping[str, Any]], facts: Mapping[str, Sequence[Mapping[str, Any]]]) -> bool:
    """Whether every clause holds on its subject's records, any one of them: a task has many pull requests. A subject
    with no record reads as one with no field set."""
    return all(
        any(
            _meets(record.get(each["field"]), each["op"], each.get("value"))
            for record in facts[each["subject"]] or [{}]
        )
        for each in clauses
    )
