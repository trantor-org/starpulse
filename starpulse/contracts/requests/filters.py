"""The `filter` string a `/api/v1` list takes: the part of AIP-160 the API supports."""

import re
from collections.abc import Callable, Mapping
from datetime import datetime
from enum import StrEnum
from operator import contains, eq, ge, gt, le, lt, ne
from typing import Any, NamedTuple, TypeIs

from starpulse.contracts.values.spelling import spelled

_TERM = re.compile(r'\s*([A-Za-z]\w*(?:\.\w+)*)\s*(<=|>=|!=|=|<|>|:)\s*("(?:\\.|[^"\\])*"|[^\s"()=!<>]+)')
_JOIN = re.compile(r"\s+(AND|OR)\s+")
_OPS: dict[str, Callable[[Any, Any], bool]] = {"=": eq, "!=": ne, "<": lt, ">": gt, "<=": le, ">=": ge, ":": contains}


class Term(NamedTuple):
    """One comparison of a filter; `value` is a datetime where the field holds a time, a float where it holds a
    number and a bool where it holds a flag."""

    field: str
    op: str
    value: Any


#: What a filter's field holds: a type, or the values of a fixed set. A term names a value of a `StrEnum` as declared,
#: and one of a tuple in any spelling.
Holds = type | tuple[str, ...]

EQUALS = ("=", "!=")
ORDERS = ("<", "<=", ">", ">=")
#: Every comparison `parse_filter` reads, in the order the document lists them.
COMPARISONS = (*EQUALS, *ORDERS, ":")


class Takes(NamedTuple):
    """What a list's filter takes for one field: the comparisons, which records a term keeps, as the document's table
    says it, and what the field holds."""

    ops: tuple[str, ...]
    keeps: str
    holds: Holds = str


def read_filter(text: str, takes: Mapping[str, Takes]) -> list[list[Term]]:
    """`parse_filter` over the fields of `takes`, which also raises `ValueError` for a comparison a field does not take."""
    if text.strip() and not takes:
        raise ValueError("this list has no filter field")
    groups = parse_filter(text, {field: each.holds for field, each in takes.items()})
    for field, op, _ in (term for group in groups for term in group):
        if op not in takes[field].ops:
            raise ValueError(f"{field} takes {' or '.join(takes[field].ops)}")
    return groups


def described(takes: Mapping[str, Takes], rule: str = "") -> str:
    """What a list's `filter` takes, as the Markdown its parameter shows: a row per field of `takes`, then `rule` and how
    terms join."""
    if not takes:
        return "This list has no field to filter by: leave `filter` out."
    rows = [f"| {name} | {' '.join(f'`{op}`' for op in each.ops)} | {_kept(each)} |" for name, each in takes.items()]
    table = "\n".join(["| Field | Use | Keeps |", "|---|---|---|", *rows])
    flags = [f"`{name}`" for name, each in takes.items() if each.holds is bool]
    values = [f"{' and '.join(flags)} take{'' if flags[1:] else 's'} `true` or `false`."] if flags else []
    if any(each.holds is datetime for each in takes.values()):
        values.append("A time names its offset, such as `2026-01-02T03:04:05Z`.")
    joins = (
        "Join comparisons with `AND` or `OR`; `OR` binds tighter, and there are no parentheses. Quote a value that holds "
        'a space, such as `"two words"`.'
    )
    return "\n\n".join(filter(None, ("Which records to list.", table, " ".join(values), rule, joins)))


def _kept(takes: Takes) -> str:
    if isinstance(takes.holds, tuple) or _is_set(takes.holds):
        return f"{takes.keeps}: {', '.join(f'`{value}`' for value in takes.holds)}"
    return takes.keeps


def _is_set(holds: Holds) -> TypeIs[type[StrEnum]]:
    return isinstance(holds, type) and issubclass(holds, StrEnum)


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
    if _is_set(held):
        if value not in tuple(held):
            raise ValueError(f"{field} takes one of {', '.join(held)}, not {value!r}")
        return Term(field, op, value)
    if held is str:
        return Term(field, op, value)
    if held is bool:
        if value.lower() not in ("true", "false"):
            raise ValueError(f"{field} takes true or false, not {value!r}")
        return Term(field, op, value.lower() == "true")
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
