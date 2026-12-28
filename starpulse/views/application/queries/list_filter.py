"""The `filter` string of a `/api/v1` list other than the Tasks': which fields each takes, and the archived records it
reaches. A list keeps the open records; an `archived` term, or a group naming only the records themselves by `id`,
reaches the archived ones too."""

from collections.abc import Mapping, Sequence
from typing import Any

from starpulse.contracts.api.dto.v1 import InvalidFilter
from starpulse.contracts.documents.doc_types import TYPES
from starpulse.contracts.requests.filters import Term, holds, parse_filter

_EQUALS = ("=", "!=")
_ARCHIVED = {"archived": _EQUALS}
#: The operators each field of each list takes.
TAKES: Mapping[str, Mapping[str, tuple[str, ...]]] = {
    "docs": {"id": _EQUALS, "type": _EQUALS, **_ARCHIVED},
    "milestones": {"id": _EQUALS, "closed": _EQUALS, **_ARCHIVED},
    "machines": {"name": _EQUALS, **_ARCHIVED},
    "policies": {"name": _EQUALS, "on": _EQUALS, **_ARCHIVED},
    "jobs": {},
    "rows": {"taskId": ("=",), "machine": ("=",), "open": _EQUALS},
    "comments": {"actor": _EQUALS},
    "taskRelations": {"taskId": ("=",), "relatedTaskId": ("=",), "done": ("=",)},
}
_FLAGS = ("archived", "closed", "done", "on", "open")
#: The values of each field that holds a fixed set.
_SETS = {("docs", "type"): TYPES}


def list_filter(resource: str, text: str) -> list[list[Term]]:
    """The groups of terms `text` names over the fields of `resource`'s list, a true-or-false field's value a bool and
    its operator `=`; raises its 400."""
    takes = TAKES[resource]
    try:
        if text.strip() and not takes:
            raise ValueError("this list has no filter field")
        fields = {field: _SETS.get((resource, field), str) for field in takes}
        return [[_term(term, takes) for term in group] for group in parse_filter(text, fields)]
    except ValueError as fault:
        raise InvalidFilter(filter=text, fault=str(fault)).refused() from fault


def _term(term: Term, takes: Mapping[str, tuple[str, ...]]) -> Term:
    field, op, value = term
    if op not in takes[field]:
        raise ValueError(f"{field} takes {' or '.join(takes[field])}")
    if field not in _FLAGS:
        return term
    if value.lower() not in ("true", "false"):
        raise ValueError(f"{field} takes true or false, not {value!r}")
    return Term(field, "=", (value.lower() == "true") == (op == "="))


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
