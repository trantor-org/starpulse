"""The `filter` string of a `/api/v1` list other than the Tasks': which fields each takes, and the archived records it
reaches. A list keeps the open records; an `archived` term, or a group naming only the records themselves by `id`,
reaches the archived ones too."""

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

from starpulse.contracts.api.dto.v1.shared import InvalidFilter
from starpulse.contracts.documents.doc_types import TYPES
from starpulse.contracts.requests.filters import EQUALS, ORDERS, Takes, Term, holds, read_filter

#: What a list that keeps its archived records apart says of them.
_UNARCHIVED = "Archived records are left out unless the filter names `archived`."
_BY_ID = f"{_UNARCHIVED[:-1]}, or only `id=`."
_TASK_NAMED = "A task is named by its key or id."
_ARCHIVED = {"archived": Takes(EQUALS, "archived or not", bool)}
_ROWS_RULE = (
    "`open=false` is refused: the list keeps every row or the open tasks' alone. `OR` joins a field only with itself."
)
_HISTORY_RULE = "`open`, `latest` and `final` take `true` alone. `OR` joins a field only with itself, and `occurredOn` with nothing."
#: What the filter of each list takes, by field.
TAKES: Mapping[str, Mapping[str, Takes]] = {
    "docs": {
        "id": Takes(EQUALS, "with this key or id"),
        "type": Takes(EQUALS, "of this type", TYPES),
        **_ARCHIVED,
    },
    "milestones": {
        "id": Takes(EQUALS, "with this key or id"),
        "closed": Takes(EQUALS, "closed or not", bool),
        **_ARCHIVED,
    },
    "machines": {"name": Takes(EQUALS, "with this name"), **_ARCHIVED},
    "policies": {"name": Takes(EQUALS, "with this name"), "on": Takes(EQUALS, "turned on or not", bool), **_ARCHIVED},
    "jobs": {},
    "rows": {
        "taskId": Takes(("=",), "of this task"),
        "machine": Takes(("=",), "on this machine"),
        "open": Takes(EQUALS, "of open tasks", bool),
    },
    "history": {
        "taskId": Takes(("=",), "of this task"),
        "key": Takes(("=",), "of the thing with this key"),
        "state": Takes(("=",), "that left it in this state"),
        "event": Takes(("=",), "of this event"),
        "occurredOn": Takes(ORDERS, "that happened then", datetime),
        "latest": Takes(("=",), "that are the newest of their thing in their machine", bool),
        "final": Takes(("=",), "that left it in a final state", bool),
        "open": Takes(("=",), "of open tasks", bool),
    },
    "comments": {"actor": Takes(EQUALS, "written by this actor")},
    "taskRelations": {
        "taskId": Takes(("=",), "of the task that waits or follows"),
        "relatedTaskId": Takes(("=",), "of the task it waits on or follows"),
        "done": Takes(("=",), "of a wait that is over or not", bool),
    },
}
#: What each list's document says of its filter below the table of its fields.
RULES: Mapping[str, str] = {
    "docs": _BY_ID,
    "milestones": _BY_ID,
    "machines": _UNARCHIVED,
    "policies": _UNARCHIVED,
    "rows": f"{_TASK_NAMED} {_ROWS_RULE}",
    "history": f"{_TASK_NAMED} {_HISTORY_RULE}",
    "taskRelations": _TASK_NAMED,
}


def list_filter(resource: str, text: str) -> list[list[Term]]:
    """The groups of terms `text` names over the fields of `resource`'s list, a true-or-false field's operator `=`;
    raises its 400."""
    try:
        return [[_flagged(term) for term in group] for group in read_filter(text, TAKES[resource])]
    except ValueError as fault:
        raise InvalidFilter(filter=text, fault=str(fault)).refused() from fault


def _flagged(term: Term) -> Term:
    return Term(term.field, "=", term.value == (term.op == "=")) if isinstance(term.value, bool) else term


def scoped(groups: list[list[Term]]) -> list[list[Term]]:
    """`groups`, kept to the open records unless a term reaches the archived ones."""
    reaches = any(
        any(term.field == "archived" for term in group) or all(term.field == "id" and term.op != "!=" for term in group)
        for group in groups
    )
    return groups if reaches else [*groups, [Term("archived", "=", False)]]


def matches(record: Mapping[str, Any], groups: Sequence[Sequence[Term]]) -> bool:
    """Whether `record`, by field name, meets every group of `groups`."""
    return all(any(holds(term, record.get(term.field)) for term in group) for group in groups)
