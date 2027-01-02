"""Milestones as stored records: each a row of `milestones`, written by compare-and-swap on its `version`.

A create inserts the row at version 1; an edit, an archive and a restore each move the row from the version they read to
the next, and a row another write moved first is refused, so no write is lost. A milestone with no row does not exist,
and before the board is attached to its event log it holds none.
"""

import json
import re
import threading
import time
from collections.abc import Callable, Collection, Mapping, Sequence
from typing import TYPE_CHECKING, Any

import _starpulse_board
from sqlalchemy import Connection, Engine, Integer, cast, func, or_, select, tuple_

from starpulse.board.adapters import item_uuid
from starpulse.board.adapters.native import docs as native_docs
from starpulse.board.adapters.sql_filter import conditions
from starpulse.board.model.milestone_moves import MILESTONE, OPENED
from starpulse.board.model.writes import Written
from starpulse.contracts.documents.doc_links import LISTED, upcast
from starpulse.contracts.requests.filters import Term
from starpulse.contracts.requests.writer import writer
from starpulse.event_log.database.pinned import writing
from starpulse.event_log.log import events as machine_events
from starpulse.event_log.readmodel.queries import MILESTONE_COUNTS
from starpulse.event_log.schema.tables import documents, milestones

if TYPE_CHECKING:  # annotation only: the event log opens the database stack, the writes load pydantic
    from starpulse.event_log.log.event_log import EventLog
    from starpulse.event_log.writer.writes import CreateMilestone

__all__ = ["archiver", "creator", "editor", "lister", "reader", "reopener", "restorer"]

_TEXTS = ("outcome", "retro")
_LISTS = ("adrs",)
_FIELDS = ("title", "outcome", "description", "retro", "adrs")
_SECTIONS = (("Outcome", "outcome"), ("Spec", "specs"), ("ADRs", "adrs"), ("Retro", "retro"))

Engines = Callable[[], Engine | None]


def _description(record: Mapping[str, Any]) -> str:
    """The stored prose, then each non-empty section as a milestone file's `## Description` holds it."""
    sections = {
        name: "\n".join(f"- {item}" for item in record[field]) if field in (*_LISTS, "specs") else record[field]
        for name, field in _SECTIONS
    }
    return "\n\n".join(
        [record["description"], *(f"## {name}\n\n{text}" for name, text in sections.items() if text)]
    ).strip()


def _detailed(stored: Mapping[str, Any], specs: Collection[str]) -> dict[str, Any]:
    """The `stored` details and the docs `specs` keys, by number, an ADR link stored as a doc's file path before links
    were ids read as its id."""
    held = sorted(dict.fromkeys(specs), key=lambda doc: int(doc.removeprefix("doc-") or 0))  # a doc's number
    return {"specs": held} | {field: upcast(stored[field]) if field in _LISTS else stored[field] for field in _FIELDS}


def opened(stored: Mapping[str, Any]) -> dict[str, Any]:
    """The key (`id`), UUID, title, description and specs of the milestone whose `stored` details and doc keys
    (`specs`) a task's open read, as its record gives them."""
    fields = _detailed(stored, stored["specs"])
    named = {"id": stored["key"], "uuid": stored["uuid"], "title": fields["title"]}
    return {**named, "description": _description(fields), "specs": fields["specs"]}


def _record(row: Any, specs: Collection[str], counts: tuple[int, int]) -> dict[str, Any]:
    """The row's fields, its `done` and `total` task counts, and the docs it owns as its specs."""
    fields = {"id": row.key, "uuid": row.id} | _detailed(row._mapping, specs)
    # a row is never renamed: it carries no keys a rename left
    return {
        **fields,
        "aliases": [],
        "description": _description(fields),
        "archived": bool(row.archived),
        "created_on": row.created_on,
        "updated_on": row.at if row.at.timestamp() else None,  # a placeholder row no write has reached holds 0
        "archived_on": row.archived_on,
        "archive_reason": row.archive_reason,
        "closed_on": row.closed_on,
        "created_by": row.created_by,
        "updated_by": row.updated_by,
        "done": counts[1],
        "total": counts[0],
    }


#: The doc keys a milestone owns as one JSON array, built once: a read pays neither building the subquery nor its cache key.
_OWNED = (
    select(func.json_group_array(documents.c.key))
    .where(documents.c.milestone_id == milestones.c.id, ~documents.c.path.startswith(LISTED))
    .scalar_subquery()
    .label("spec_keys")
)


def _records(
    db: Connection, done: str | None, *where: Any, order: tuple = (), limit: int | None = None
) -> list[dict[str, Any]]:
    """The milestones `where` keeps, each with its specs and its unarchived tasks, all and those in the `done` lane, read
    on one statement: a row per milestone, its doc keys one JSON array."""
    asked = select(milestones, _OWNED, MILESTONE_COUNTS).where(*where).order_by(*order).limit(limit)
    return [
        _record(row, json.loads(row.spec_keys), json.loads(row.counts))
        for row in db.execute(asked, {"finished": done or ""})
    ]


def _named(*names: object) -> Any:
    """The milestones `names` name by id or UUID."""
    return or_(milestones.c.key.in_(names), milestones.c.id.in_(names))


def _row(db: Connection, milestone: str) -> Any:
    return db.execute(select(milestones).where(_named(milestone))).first()


def _number(milestone: str) -> int:
    return int(re.sub(r"\D", "", milestone) or 0)


def _value(field: str, value: Any) -> Any:
    """A detail as the store holds it, or a ValueError naming what it must be."""
    if field in _LISTS:
        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
            raise ValueError(f"{field} must be a list of text")
        return native_docs.linked(field, [item for item in value if item.strip()])
    if not isinstance(value, str):
        raise ValueError(f"{field} must be text")
    return value.strip()


def lister(engine: Engines, done: str | None) -> Callable[[], list[Mapping[str, Any]]]:
    """A board reader of every open milestone by ascending number, each counting its tasks in the `done` lane."""

    def listed() -> list[Mapping]:
        if (bound := engine()) is None:
            return []
        with bound.connect() as db:
            held = _records(db, done, milestones.c.archived.is_(False))
        return sorted(held, key=lambda record: _number(record["id"]))

    return listed


def pager(engine: Engines, done: str | None) -> Callable[..., tuple[list[tuple[tuple[int, str], Mapping]], int]]:
    """A board reader of the first `limit` milestones the terms of `groups` (`id`, `archived`, `closed`) keep that
    follow `after`, each at its place (its number and UUID), by place, and how many they keep."""

    def paged(groups: list[list[Term]], after: tuple[int, str] | None, limit: int, /):
        if (bound := engine()) is None:
            return [], 0
        number = cast(func.substr(milestones.c.key, 3), Integer)
        columns = {
            "id": _named,
            "archived": lambda value: milestones.c.archived.is_(value),
            "closed": lambda value: milestones.c.closed_on.is_not(None) if value else milestones.c.closed_on.is_(None),
        }
        # a group of ids is one `IN`: a condition for each id cost more than reading the rows
        kept = [
            _named(*(term.value for term in group))
            if all((term.field, term.op) == ("id", "=") for term in group)
            else conditions([group], columns)[0]
            for group in groups
        ]
        following = [tuple_(number, milestones.c.id) > after] if after else []
        with bound.connect() as db:
            found = _records(db, done, *kept, *following, order=(number, milestones.c.id), limit=limit)
            # a first page short of `limit` holds every match: a count would be one more statement for the same number
            if after is None and len(found) < limit:
                total = len(found)
            else:
                total = db.execute(select(func.count()).select_from(milestones).where(*kept)).scalar_one()
        return [((_number(record["id"]), record["uuid"]), record) for record in found], total

    return paged


def reader(engine: Engines, done: str | None) -> Callable[[Sequence[str]], list[Mapping[str, Any] | None]]:
    """A board reader of the records of the milestones named by id or UUID, archived ones included, in that order with
    None for a name no milestone has, read on one statement; each counts its tasks in the `done` lane."""

    def read(named: Sequence[str], /) -> list[Mapping | None]:
        if (bound := engine()) is None:
            return [None for _ in named]
        with bound.connect() as db:
            found = _records(db, done, _named(*named))
        held = {name: record for record in found for name in (record["id"], record["uuid"])}
        return [held.get(name) for name in named]

    return read


def creator(engine: Engines) -> Callable[..., Written]:
    """A board writer that stores a new milestone under the next id past every stored one, in the transaction that
    appends its opened event to `log` when given one, so the row and the event land together or neither does."""
    lock = threading.Lock()  # two adds must not both take the same next id

    def create(title: str, details: Mapping[str, Any], log: EventLog | None = None, /) -> Written:
        if (bound := engine()) is None:
            return Written(False, "the board is not attached to its history store, so it stores no milestone")
        if not title.strip():
            return Written(False, "a milestone needs a title")
        try:
            if unknown := sorted(details.keys() - {*_TEXTS, *_LISTS}):
                raise ValueError(f"{unknown[0]} is not a milestone detail")
            given = {field: _value(field, value) for field, value in details.items()}
        except ValueError as refusal:
            return Written(False, str(refusal))
        from starpulse.event_log.writer.writes import CreateMilestone  # noqa: PLC0415 -- loading a board loads no pydantic

        texts: dict[str, Any] = {"outcome": "", "description": "", "retro": "", "adrs": []} | given
        uuid, by = item_uuid.mint(), writer()
        write = CreateMilestone(uuid=uuid, title=title.strip(), at=time.time(), by=by, opened=None, **texts)
        if (made := _created_by_writer(bound, write, log)) is not None:
            return made
        with lock:
            record = write.model_dump_json()
            if log is None:
                with writing(bound) as db:  # the key drawn and the row under it, under one write lock
                    milestone = _starpulse_board.next_milestone(db)
                    _starpulse_board.create_milestone(db, record, milestone)
            else:
                with bound.connect() as db:
                    milestone = _starpulse_board.next_milestone(db)
                written: list[bool] = []

                def store(db: Connection, _cursor: int) -> None:
                    _starpulse_board.create_milestone(db, record, milestone)
                    written.append(True)

                appended = machine_events.publish(
                    MILESTONE,
                    OPENED,
                    actor="starpulse",
                    run=milestone,
                    event_id=f"{MILESTONE}:{milestone}:{OPENED}",
                    log=log,
                    then=store,
                )
                if appended is None or not written:
                    return Written(False, f"{milestone} was not stored: its opened event could not be appended")
        return Written(True, milestone, uuid=write.uuid)

    return create


def _created_by_writer(bound: Engine, write: CreateMilestone, log: EventLog | None) -> Written | None:
    """`create` made by the store's writer, which draws the key and names it in the opened event; None when no writer
    holds the store."""
    from starpulse.event_log.writer import client  # noqa: PLC0415 -- loading a native board loads no pydantic

    if not client.routes(bound.url.database):
        return None
    sent = None
    if log is not None:
        fields = machine_events.fields_of(MILESTONE, OPENED, actor="starpulse", run="m-?")  # the writer names it
        if (sent := log.told(machine_events.STREAM, fields, f"{MILESTONE}:{OPENED}")) is None:
            return None
        write = write.model_copy(update={"opened": {"fields": fields, "edge": sent.edge}})
    try:
        key = client.send(bound.url.database, write)
    except (client.WriteFailed, client.WriteInvalid) as refusal:
        return Written(False, f"the milestone was not stored: {refusal}")
    if key is None:
        return None
    if log is not None and sent is not None:
        log.followed(sent, True, f"{MILESTONE}:{key}:{OPENED}")
    return Written(True, key, uuid=write.uuid)


def editor(engine: Engines) -> Callable[[str, Mapping[str, Any]], Written]:
    """A board writer that applies every change to a stored milestone in one write, or refuses the whole edit."""

    def edit(milestone: str, changes: Mapping[str, Any], /) -> Written:
        if (found := _stored(engine, milestone)) is None:
            return _missing(milestone)
        bound, row = found
        milestone = row.key
        try:
            if unknown := sorted(changes.keys() - {"title", *_TEXTS, *_LISTS}):
                raise ValueError(f"{unknown[0]} is not an editable field")
            if "title" in changes and (not isinstance(changes["title"], str) or not changes["title"].strip()):
                raise ValueError("title must be text that is not blank")
            fields = {field: _value(field, value) for field, value in changes.items()}
        except ValueError as refusal:
            return Written(False, f"{milestone}: {refusal}")
        if not _write(bound, row, fields):
            return _moved(milestone)
        return Written(True, f"Updated milestone {milestone}")

    return edit


def archiver(engine: Engines, holding: Callable[[Collection[str]], list[str] | None]) -> Callable[..., Written]:
    """A board writer that archives a stored milestone once every task in it is done, keeping the `reason` given.

    `holding` answers the open tasks filed under a milestone's id or title, or None while no task can be read: a
    milestone holding one, or whose tasks cannot be read, is refused and stays open.
    """

    def archive(milestone: str, reason: str | None = None, /) -> Written:
        if (found := _stored(engine, milestone)) is None:
            return _missing(milestone)
        bound, row = found
        milestone = row.key
        if (open_tasks := holding({milestone, row.title})) is None:
            return Written(
                False, f"{milestone}: the board reads no task history yet, so it cannot tell its tasks are done"
            )
        if open_tasks:
            return Written(
                False,
                f"{milestone} holds open tasks {', '.join(open_tasks)}: a milestone is archived once every task in it is done",
            )
        try:
            saved = _write(bound, row, {"archived": True, "archive_reason": reason})
        except ValueError as refused:  # the write rules read the open tasks again as they write
            return Written(False, str(refused))
        if not saved:
            return _moved(milestone)
        return Written(True, f"Archived milestone {milestone}")

    return archive


def restorer(engine: Engines, restore_doc: Callable[..., Written]) -> Callable[[str], Written]:
    """A board writer that returns an archived stored milestone to the open ones.

    Each spec the milestone names comes back with it, a spec already open left as it is.
    """

    def restore(milestone: str, /) -> Written:
        if (found := _stored(engine, milestone)) is None:
            return _missing(milestone)
        bound, row = found
        milestone = row.key
        if not row.archived:
            return Written(False, f"{milestone} is already open")
        if not _write(bound, row, {"archived": False}):
            return _moved(milestone)
        with bound.connect() as db:
            specs = _records(db, None, milestones.c.id == row.id)[0]["specs"]
        for spec in specs:
            restore_doc(spec)
        return Written(True, f"Restored milestone {milestone}")

    return restore


def reopener(engine: Engines, restore_doc: Callable[..., Written]) -> Callable[[str], None]:
    """Restores the archived milestone named by id or title in any case, unless an open one has that name: a task in it
    is open again, and a milestone reads archived only while every task in it is done."""
    restore = restorer(engine, restore_doc)

    def reopen(name: str) -> None:
        wanted = name.strip().casefold()
        if not wanted or (bound := engine()) is None:
            return
        listed = func.json_array(milestones.c.key, milestones.c.title, milestones.c.archived)
        with bound.connect() as db:
            # an open milestone under this very key, every write's usual case, is read by its index, with no scan
            if db.execute(select(milestones.c.archived).where(milestones.c.key == name.strip())).scalar() is False:
                return
            # one row for the whole table: each row returned can wait on the interpreter lock, and SQL folds only ASCII
            held = json.loads(db.execute(select(func.json_group_array(listed))).scalar_one())
        named = [(key, archived) for key, title, archived in held if wanted in {key.casefold(), title.casefold()}]
        if all(archived for _, archived in named):
            for key, _ in named:
                restore(key)

    return reopen


def _missing(milestone: str) -> Written:
    return Written(False, f"{milestone} is not a stored milestone")


def _stored(engine: Engines, milestone: str) -> tuple[Engine, Any] | None:
    """The attached engine and the row `milestone` names by key or UUID, else None: a write swaps the row by its version."""
    if (bound := engine()) is None:
        return None
    with bound.connect() as db:
        return None if (row := _row(db, milestone)) is None else (bound, row)


def _moved(milestone: str) -> Written:
    return Written(False, f"{milestone}: it changed while it was written, so send the change again", transient=True)


def _write(bound: Engine, row: Any, values: Mapping[str, Any]) -> bool:
    """Save `values` on `row`'s milestone and move it from the version `row` was read at to the next, by the store's
    writer or here by its rules; false when another write moved it first, ValueError for an archive they refuse."""
    from starpulse.event_log.writer import client  # noqa: PLC0415 -- loading a native board loads no pydantic
    from starpulse.event_log.writer.writes import UpdateMilestone  # noqa: PLC0415 -- same

    changes = dict(values)
    write = UpdateMilestone(uuid=row.id, version=row.version, changes=changes, at=time.time(), by=writer())
    if (sent := client.send(bound.url.database, write)) is not None:
        return sent
    with writing(bound) as db:
        return json.loads(_starpulse_board.update_milestone(db, write.model_dump_json()))
