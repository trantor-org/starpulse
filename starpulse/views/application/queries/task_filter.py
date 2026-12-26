"""The `filter` string of `GET /api/v1/tasks` as a selection of Tasks.

Fields: `state`, `assignee`, `source`, `milestoneId` (a UUID or key) take `=` and `!=`, and `id` (a UUID or key) `:`
too; `labels` and `q` (text in a key, title or label) take `:`; `pull` takes `=`; `archived` and `ended` take `=` and
`!=` of `true` or `false`; `completedOn` and `archivedOn` take `<`, `<=`, `>` and `>=`. A list keeps the Board's open Tasks and
the Done ones it draws; `id =` reaches every Task named, archived and long done too, and `archived`, `completedOn` and
`archivedOn` choose what is in reach, so each of the four joins by `OR` only with itself."""

from dataclasses import replace
from datetime import datetime

from starpulse.board.model.board_feed import BoardFeed
from starpulse.contracts.api.dto.v1 import InvalidFilter
from starpulse.contracts.filters import Term, parse_filter
from starpulse.contracts.pull_urls import cited_pull
from starpulse.event_log.readmodel.hot_sql import Selection

_EQUALS = ("=", "!=")
_COMPARES = ("<", "<=", ">", ">=")
#: The operators each field takes.
_TAKES = {
    "id": (*_EQUALS, ":"),
    "state": _EQUALS,
    "assignee": _EQUALS,
    "source": _EQUALS,
    "milestoneId": _EQUALS,
    "labels": (":",),
    "q": (":",),
    "pull": ("=",),
    "archived": _EQUALS,
    "ended": _EQUALS,
    "completedOn": _COMPARES,
    "archivedOn": _COMPARES,
}
#: The fields a filter of the Tasks takes.
FIELDS = frozenset(_TAKES)
_TIMES = ("completedOn", "archivedOn")
_FIELDS = {field: datetime if field in _TIMES else str for field in _TAKES}
#: The fields that reach Tasks the Board no longer draws.
_REACHING = ("id", "archived", *_TIMES)


def _listed(words: tuple[str, ...] | list[str], joint: str) -> str:
    return f" {joint} ".join(filter(None, (", ".join(words[:-1]), words[-1])))


def operators() -> str:
    """Each field with the operators it takes, the fields that take the same ones named together."""
    fields: dict[tuple[str, ...], list[str]] = {}
    for field, ops in _TAKES.items():
        fields.setdefault(ops, []).append(field)
    return "; ".join(f"{_listed(names, 'and')} with {_listed(ops, 'or')}" for ops, names in fields.items())


def filtered(text: str, feed: BoardFeed) -> Selection:
    """The Tasks `text` keeps; raises its 400."""
    try:
        groups = [_group(group, feed) for group in parse_filter(text, _FIELDS)]
    except ValueError as fault:
        raise InvalidFilter(filter=text, fault=str(fault)).refused() from fault
    return _reaching(Selection(terms=groups, by_archival=True))


def _group(group: list[Term], feed: BoardFeed) -> list[Term]:
    """The terms of one `OR` group as SQL takes them: an `=` field's values gathered into one list, each `!=` alone."""
    fields = {term.field for term in group}
    if len(fields) > 1 and (reaching := [field for field in _REACHING if field in fields]):
        raise ValueError(f"{reaching[0]} joins by OR only with {reaching[0]}")
    listed: dict[str, list[str]] = {}
    out: list[Term] = []
    for field, op, value in group:
        if op not in _TAKES[field]:
            raise ValueError(f"{field} takes {' or '.join(_TAKES[field])}")
        if field in _TIMES:
            out.append(Term(field, op, value.timestamp()))
        elif field in ("archived", "ended"):
            out.append(Term(field, "=", _flag(field, value) == (op == "=")))
        elif field == "q":
            out.append(Term(field, op, value.lower()))
        elif field == "pull":
            out.append(Term(field, op, _pull(feed, value)))
        else:
            held = feed.roles.keyed(value) if field == "state" else value
            if op == "!=":
                out.append(Term(field, op, [held]))
            else:
                listed.setdefault(field, []).append(held)
    return out + [Term(field, "=", values) for field, values in listed.items()]


def _flag(field: str, value: str) -> bool:
    if value.lower() not in ("true", "false"):
        raise ValueError(f"{field} takes true or false, not {value!r}")
    return value.lower() == "true"


def pull_ref(feed: BoardFeed, named: str) -> str | None:
    """The link reference of the pull request `named` names, None when it names none."""
    found = cited_pull(feed.changes, named)
    return f"change:github:{found.repo}:{found.number}" if found else None


def _pull(feed: BoardFeed, value: str) -> str:
    if not (ref := pull_ref(feed, value)):
        raise ValueError(f"pull {value!r} names no pull request")
    return ref


def _reaching(selection: Selection) -> Selection:
    """`selection` with the scope its terms need: every Task its terms can keep, which the terms then narrow."""
    for group in selection.terms:
        field = group[0].field
        lows = [term.value for term in group if term.op.startswith(">")]
        low = min(lows) if len(lows) == len(group) else None
        if field == "id" and all(term.op == "=" for term in group):
            selection = replace(selection, reaches_archived=True, every=True)
        elif field == "archived":
            kept = {term.value for term in group}
            if len(kept) == 1:
                selection = replace(selection, archived=kept.pop())
            else:
                selection = replace(selection, reaches_archived=True)
        elif field == "archivedOn":
            shelved = selection.shelved if low is None else max(low, selection.shelved or low)
            selection = replace(selection, archived=True, shelved=shelved)
        elif field == "completedOn":
            selection = replace(selection, completed=max(low or 0.0, selection.completed or 0.0))
    return selection
