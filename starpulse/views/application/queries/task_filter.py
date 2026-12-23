"""The `filter` string of `GET /api/v1/tasks` as a selection of Tasks.

Fields: `state`, `assignee`, `source`, `milestoneId` (a UUID or key) take `=` and `!=`, and `id` (a UUID or key) `:`
too; `labels` and `q` (text in a key, title or label) take `:`; `pull` takes `=`; `archived` takes `=` and `!=` of
`true` or `false`; `completedOn` and `archivedOn` take `<`, `<=`, `>` and `>=`. A list keeps the Board's open Tasks and
the Done ones it draws; `id` reaches the archived too, and `archived`, `completedOn` and `archivedOn` choose what is in
reach, so each of the four joins by `OR` only with itself."""

from dataclasses import replace
from datetime import datetime

from starpulse.board.model.board_feed import BoardFeed
from starpulse.contracts.api.dto.v1 import InvalidFilter
from starpulse.contracts.filters import Term, parse_filter
from starpulse.event_log.readmodel.hot_sql import Selection
from starpulse.sessions.identity import assignees_naming
from starpulse.views.application.queries.task_list import pull_ref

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
    "completedOn": _COMPARES,
    "archivedOn": _COMPARES,
}
_TIMES = ("completedOn", "archivedOn")
_FIELDS = {field: datetime if field in _TIMES else str for field in _TAKES}
#: The fields that reach Tasks the Board no longer draws.
_REACHING = ("id", "archived", *_TIMES)


def filtered(text: str, feed: BoardFeed) -> Selection:
    """The Tasks `text` keeps, its holders still to be matched (`holding`); raises its 400."""
    try:
        groups = [_group(group, feed) for group in parse_filter(text, _FIELDS)]
    except ValueError as fault:
        raise InvalidFilter(filter=text, fault=str(fault)).refused() from fault
    return _reaching(Selection(terms=groups, by_archival=True))


def holding(selection: Selection, feed: BoardFeed) -> Selection:
    """`selection` with each `assignee` term naming the holder ids of its session."""
    if not any(term.field == "assignee" for group in selection.terms for term in group):
        return selection
    # Only its own Tasks' holders are matched: each costs a read of that session's files, and the Board keeps every
    # holder it ever had.
    others = [group for group in selection.terms if all(term.field != "assignee" for term in group)]
    holders = feed.assignees(replace(selection, terms=others))
    named = lambda names: sorted({held for name in names for held in assignees_naming(holders, name)})  # noqa: E731
    terms = [
        [term._replace(value=named(term.value)) if term.field == "assignee" else term for term in group]
        for group in selection.terms
    ]
    return replace(selection, terms=terms)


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
        elif field == "archived":
            out.append(Term(field, "=", _flag(value) == (op == "=")))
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


def _flag(value: str) -> bool:
    if value.lower() not in ("true", "false"):
        raise ValueError(f"archived takes true or false, not {value!r}")
    return value.lower() == "true"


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
            selection = replace(selection, reaches_archived=True)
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
