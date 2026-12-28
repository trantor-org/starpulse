"""The `filter` string a `/api/v1` list takes: the part of AIP-160 the API supports."""

import re
from collections.abc import Callable, Mapping
from datetime import datetime
from operator import contains, eq, ge, gt, le, lt, ne
from typing import Any, NamedTuple

from starpulse.contracts.values.spelling import spelled

_TERM = re.compile(r'\s*([A-Za-z]\w*)\s*(<=|>=|!=|=|<|>|:)\s*("(?:\\.|[^"\\])*"|[^\s"()=!<>]+)')
_JOIN = re.compile(r"\s+(AND|OR)\s+")
_OPS: dict[str, Callable[[Any, Any], bool]] = {"=": eq, "!=": ne, "<": lt, ">": gt, "<=": le, ">=": ge, ":": contains}


class Term(NamedTuple):
    """One comparison of a filter; `value` is a datetime where the field holds a time and a float where it holds a
    number."""

    field: str
    op: str
    value: Any


#: What a filter's field holds: a type, or the values of a fixed set, which a term names in any spelling.
Holds = type | tuple[str, ...]


def parse_filter(text: str, fields: Mapping[str, Holds]) -> list[list[Term]]:
    """The terms `text` names over `fields` (each a `Holds`), as groups that must all hold, each by any one of
    its terms (`OR` binds tighter than `AND`, as AIP-160 has it); raises `ValueError` saying what it cannot read."""
    groups: list[list[Term]] = []
    text, at, joined = text.strip(), 0, "AND"
    while at < len(text):
        if (found := _TERM.match(text, at)) is None:
            raise ValueError(f"expected `<field> <operator> <value>` at {text[at:]!r}")
        term = _term(*found.groups(), fields)
        if joined == "AND":
            groups.append([term])
        else:
            groups[-1].append(term)
        if (at := found.end()) == len(text):
            break
        if (join := _JOIN.match(text, at)) is None or join.end() == len(text):
            raise ValueError(f"expected AND or OR and another term at {text[at:]!r}")
        at, joined = join.end(), join[1]
    return groups


def _term(field: str, op: str, value: str, fields: Mapping[str, Holds]) -> Term:
    if field not in fields:
        raise ValueError(f"{field!r} is not a field of this list: name one of {', '.join(fields)}")
    if value.startswith('"'):
        value = re.sub(r"\\(.)", r"\1", value[1:-1])
    if isinstance(held := fields[field], tuple):
        return Term(field, op, spelled(value, held))
    if held is str:
        return Term(field, op, value)
    if op == ":":
        raise ValueError(f"{field} is {'a number' if fields[field] is float else 'a time'}, which `:` does not compare")
    if fields[field] is float:
        try:
            return Term(field, op, float(value))
        except ValueError:
            raise ValueError(f"{field} takes a number, not {value!r}") from None
    try:
        at = datetime.fromisoformat(value)
    except ValueError:
        at = None
    if at is None or at.tzinfo is None:
        raise ValueError(f"{field} takes a time with its offset, such as 2026-01-02T03:04:05Z, not {value!r}")
    return Term(field, op, at)


def holds(term: Term, held: Any) -> bool:
    """Whether `held`, the record's value of `term.field`, meets `term`; a record holding none meets only `!=`."""
    return term.op == "!=" if held is None else _OPS[term.op](held, term.value)
