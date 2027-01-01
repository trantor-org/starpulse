"""`GET /api/v1/machines/{name}/history`: what happened in one machine, or with `-` in every one, newest first."""

from collections.abc import Callable
from datetime import timedelta
from typing import Annotated

from pydantic import Field, TypeAdapter

from starpulse.board.model.board_feed import BoardFeed
from starpulse.contracts.api.dto.errors import NotHere
from starpulse.contracts.api.dto.v1.records import HistoryRequestV1, MachineHistoryV1
from starpulse.contracts.api.dto.v1.shared import InvalidFilter
from starpulse.contracts.requests.filters import Term
from starpulse.event_log.database.pinned import connected
from starpulse.event_log.readmodel import task_uuid
from starpulse.event_log.readmodel.machine import history as machine_history
from starpulse.machine_engine.model.transitions import Table
from starpulse.views.application.queries.list_filter import list_filter
from starpulse.views.application.queries.page_tokens import page_place, page_token
from starpulse.views.application.queries.record_reads_v1 import size_of

#: The machine name that reads every machine at once (AIP-159).
EVERY = "-"
#: The most entries a page holds, and the most of one over everything on every machine: each is answered inside the
#: 200 ms endpoint budget.
MAX_ENTRIES, MAX_OF_EVERYTHING = 500, 100
_FIRST, _END = machine_history.Kept.since, machine_history.Kept.until
#: A `Place` a page can end on, then the filter: a time the read model can date and a `seq` SQLite can hold.
_PLACE = TypeAdapter(tuple[Annotated[int, Field(ge=_FIRST, lt=_END)], Annotated[int, Field(ge=0, lt=2**63)], str, str])


def list_history(
    asked: HistoryRequestV1, machine: str, feed: BoardFeed, position: Callable[[], int]
) -> MachineHistoryV1:
    groups = _groups(asked.filter)
    if machine != EVERY and machine not in feed.machines:
        raise NotHere(noun="machine", ref=machine, known=sorted(feed.machines)).refused()
    listed = f"{machine} {asked.filter}"  # a token reads on in the list it is of
    kept = _kept([machine] if machine != EVERY else list(feed.machines), groups, feed)
    after = machine_history.Place(*page_place(asked.pageToken, listed, _PLACE)[:-1]) if asked.pageToken else None
    most = MAX_OF_EVERYTHING if machine == EVERY and kept.subjects is None else MAX_ENTRIES
    at = position()  # before the entries: a change after it is replayed, none is missed
    with connected(feed.engine) as db:
        entries, total, last = machine_history.page(db, kept, after, size_of(most, asked.pageSize))
    token = page_token(last, listed) if last else ""
    return MachineHistoryV1.model_validate(
        {"position": at, "history": entries, "nextPageToken": token, "totalSize": total}
    )


def _groups(text: str) -> list[list[Term]]:
    groups = list_filter("history", text)
    for group in groups:
        (field, *others) = {term.field for term in group}
        if others or (field in ("open", "latest", "final") and not all(term.value for term in group)):
            raise _refused(text, "a field joins by OR only with itself, and open, latest and final take `= true`")
        if field == "occurredOn" and len(group) > 1:
            raise _refused(text, "occurredOn joins only by AND")
    return groups


def _kept(machines: list[str], groups: list[list[Term]], feed: BoardFeed) -> machine_history.Kept:
    ids = _subjects([term for group in groups for term in group if term.field in ("taskId", "key")], feed)
    subjects: set[str] | None = None
    latest = False
    since, until = _FIRST, _END
    terms: list[list[Term]] = []
    for group in groups:
        field = group[0].field
        among: set[str] | None = None
        if field in ("taskId", "key"):
            among = {ids[term] for term in group if term in ids}
        elif field == "open":
            among = _uuids(feed.open_keys(), feed)
        elif field == "latest":
            latest = True
        elif field == "occurredOn":
            at = (group[0].value - machine_history.EPOCH) // timedelta(microseconds=1) + (group[0].op in ("<=", ">"))
            at = min(max(at, _FIRST), _END)
            since, until = (max(since, at), until) if group[0].op[0] == ">" else (since, min(until, at))
        else:
            terms.append(group)
        if among is not None:
            subjects = among if subjects is None else subjects & among
    finals = {(name, state) for name in machines for state in Table(feed.machines[name]).finals}
    return machine_history.Kept(machines, subjects, terms, latest, finals, since, until)


def _refused(text: str, fault: str) -> Exception:
    return InvalidFilter(filter=text, fault=fault).refused()


def _subjects(named: list[Term], feed: BoardFeed) -> dict[Term, str]:
    """What the store files the history of each thing `named` under: a task's id, or for a `key` of no task itself."""
    if not named:
        return {}
    located = feed.locate_many([str(term.value) for term in named])
    with connected(feed.engine) as db:
        ids = task_uuid.uuids(db, {key for key, *_ in located.values()})
    found = {term: ids.get(located[str(term.value)][0]) for term in named}
    return {term: held or str(term.value) for term, held in found.items() if held or term.field == "key"}


def _uuids(keys: set[str], feed: BoardFeed) -> set[str]:
    with connected(feed.engine) as db:
        return set(task_uuid.uuids(db, keys).values())
