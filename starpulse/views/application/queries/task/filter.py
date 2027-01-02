"""The `filter` string of `GET /api/v1/tasks` as a selection of Tasks.

A list keeps every Task not archived; `id =` reaches every Task named, archived ones too, and `archived`, `completedOn`
and `archivedOn` choose what is in reach, so each of the four joins by `OR` only with itself."""

from collections.abc import Mapping
from dataclasses import replace
from datetime import datetime
from operator import ge, gt, le, lt
from typing import Any

from starpulse.board.model.board_feed import BoardFeed
from starpulse.contracts.api.dto.v1.shared import InvalidFilter
from starpulse.contracts.pulls.pull_urls import cited_pull
from starpulse.contracts.requests.filters import EQUALS, ORDERS, Takes, Term, read_filter
from starpulse.event_log.readmodel.hot_sql import Selection
from starpulse.event_log.schema.tables import stored

_COMPARED = dict(zip(ORDERS, (lt, le, gt, ge), strict=True))
#: What the filter of the Tasks takes, by field.
TAKES = {
    "id": Takes((*EQUALS, ":"), "with this key or id"),
    "state": Takes(EQUALS, "in this lane"),
    "machineStateId": Takes(EQUALS, "in the machine state with this UUID, or one nested under it"),
    "assignee": Takes(EQUALS, "held by this session"),
    "sessionId": Takes(EQUALS, "held by the session with this UUID"),
    "source.producer": Takes(EQUALS, "filed by this program"),
    "source.key": Takes(EQUALS, "filed under this key of its program"),
    "milestoneId": Takes(EQUALS, "in this milestone"),
    "labels": Takes((":",), "with this label"),
    "q": Takes((":",), "with this text"),
    "pull": Takes(("=",), "of this pull request"),
    "archived": Takes(EQUALS, "archived or not", bool),
    "ended": Takes(EQUALS, "finished or not", bool),
    "completedOn": Takes(ORDERS, "finished then", datetime),
    "archivedOn": Takes(ORDERS, "archived then", datetime),
}
#: What the document says of the filter below the table of its fields.
RULE = (
    "`q` searches the key, title and labels. `milestoneId` takes a key or an id, `pull` a URL or `owner/name#12`, and "
    '`assignee=""` and `sessionId=""` keep the tasks no session holds, `sessionId!=""` those any session does, and '
    '`source.producer=""` those with no source.\n\n'
    "Left out, the list holds every task that is not archived. `id=`, `archived`, `completedOn` and `archivedOn` reach "
    "archived tasks too, and `OR` joins each of these four fields only with itself."
)
_TIMES = ("completedOn", "archivedOn")
#: The fields that choose which Tasks are in reach.
_REACHING = ("id", "archived", *_TIMES)


def filtered(text: str, feed: BoardFeed) -> Selection:
    """The Tasks `text` keeps; raises its 400."""
    try:
        groups = [_group(group, feed) for group in read_filter(text, TAKES)]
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
        if field in _TIMES:
            out.append(Term(field, op, value.timestamp()))
        elif field in ("archived", "ended"):
            out.append(Term(field, "=", value == (op == "=")))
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


def keeps(selection: Selection, listed: Mapping[str, Any], done: str) -> bool:
    """Whether the list `selection` names holds the announced Task `listed`: the conditions `hot_sql` puts on its row,
    for a `selection` of `filtered`; `done` is the key of the Board's done lane."""
    return _in_scope(selection, listed, done) and all(
        any(_meets(term, listed) for term in group) for group in selection.terms
    )


def _in_scope(selection: Selection, listed: Mapping[str, Any], done: str) -> bool:
    archived, completed = listed["archived"], listed["completed"]
    if selection.archived is not None and (archived is not None) != selection.archived:
        return False
    if selection.shelved is None and selection.completed is None:
        return archived is None or selection.archived is not None or selection.reaches_archived
    if selection.shelved is not None and not (archived and archived >= stored(selection.shelved)):
        return False
    if selection.completed is None:
        return True
    since = stored(selection.completed)
    finished = bool(archived) or listed["card"]["state"] == done
    return finished and listed["updated"] >= since and completed is not None and completed >= since


def _meets(term: Term, listed: Mapping[str, Any]) -> bool:
    field, op, value = term
    card = listed["card"]
    if field == "archived":
        return (listed["archived"] is not None) == value
    if field == "ended":
        return listed["ended"] == value
    if field in _TIMES:
        at = listed["completed" if field == "completedOn" else "archived"]
        return at is not None and _COMPARED[op](at, stored(value))
    if field == "q":
        texts = (card["key"], card["title"], *card["labels"])
        # as SQLite's `lower`, which folds ASCII alone, for a needle of ASCII
        return any(value in (text.encode().lower().decode() if value.isascii() else text.lower()) for text in texts)
    if field == "pull":
        return value.lower() in listed["pulls"]
    return set(value).isdisjoint(_values(field, listed)) == (op == "!=")


def _values(field: str, listed: Mapping[str, Any]) -> tuple[str, ...]:
    """The values of the Task that an `=` term on `field` may name."""
    card = listed["card"]
    if field == "id":
        return card["key"], card["id"]
    if field == "machineStateId":
        return (*listed["states"], listed["phase"])
    if field.startswith("source."):
        return ((card["source"] or {}).get(field.removeprefix("source."), ""),)
    if field == "milestoneId":
        return card["milestoneId"], listed["milestone"]
    if field == "labels":
        return tuple(card["labels"])
    if field == "sessionId":
        return (card["sessionId"] or "",)
    if field == "assignee":
        if not (holder := listed["holder"]):
            return (holder,)
        return (holder, *(held for session, ids in listed["links"] for held in (session, *(ids or ()))))
    return (card[field],)
