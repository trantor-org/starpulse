"""Milestones as stored records: each a row of `starpulse_milestones` written with its event on the `milestone` stream.

A create appends `milestone-created` with every field, an edit `milestone-edited` with the fields it changed, an archive
`milestone-archived` and a restore `milestone-restored`, each in the transaction that writes the row, so the row is the
stream's fold. `import_files` gives each milestone file with no row its row with a `milestone-imported` event, and the
board runs it at attach; `compare` reports where a file and its row disagree; a milestone with no row is read, edited, archived and restored as its file: `native_milestones`
is the fallback, and before the board is attached to its event log it is the whole adapter.
"""

import re
import threading
from collections.abc import Callable, Collection, Mapping
from pathlib import Path
from typing import Any

from sqlalchemy import Connection, Engine, insert, select, update
from sqlalchemy.exc import IntegrityError

from starpulse.board.adapters import item_uuid, native_docs, native_milestones
from starpulse.board.adapters.native_doc_index import index_of
from starpulse.board.model.seam import (
    RETRO_MARKER,
    MilestoneArchiver,
    MilestoneCreator,
    MilestoneEditor,
    MilestoneLister,
    MilestoneReader,
    MilestoneRestorer,
    Written,
)
from starpulse.contracts.doc_links import upcast
from starpulse.event_log.store import EventStore, NewEvent, StaleVersion, StoredEvent
from starpulse.event_log.tables import milestones

__all__ = [
    "KIND", "archiver", "compare", "creator", "editor", "import_files", "lister", "reader", "reopener", "restorer"]

KIND = "milestone"
WRITER = "board-api"
_TEXTS = ("outcome", "retro")
_LISTS = ("specs", "adrs")
_FIELDS = ("id", "title", "outcome", "description", "retro", "specs", "adrs")
_SECTIONS = (("Outcome", "outcome"), ("Spec", "specs"), ("ADRs", "adrs"), ("Retro", "retro"))
#: The fields an imported row is compared on with its file; the description is compared as its non-empty sections.
_COMPARED = ("title", "outcome", "specs", "adrs", "retro", "archived")

Engines = Callable[[], Engine | None]


def _description(record: Mapping[str, Any]) -> str:
    """The stored prose, then each non-empty section as a milestone file's `## Description` holds it."""
    sections = {
        name: "\n".join(f"- {item}" for item in record[field]) if field in _LISTS else record[field] for name, field in _SECTIONS
    }
    return "\n\n".join([record["description"], *(f"## {name}\n\n{text}" for name, text in sections.items() if text)]).strip()


def _record(row: Any) -> dict[str, Any]:
    """The row's fields, a spec or ADR link stored as a doc's file path before links were ids read as its id."""
    fields = {field: upcast(row._mapping[field]) if field in _LISTS else row._mapping[field] for field in _FIELDS}
    return {**fields, "description": _description(fields), "archived": bool(row.archived)}


def _row(db: Connection, milestone: str) -> Any:
    return db.execute(select(milestones).where(milestones.c.id == milestone)).first()


def _number(milestone: str) -> int:
    return int(re.sub(r"\D", "", milestone) or 0)


def _value(field: str, value: Any, root: Path) -> Any:
    """A detail as the store holds it, a doc a spec or ADR link names as its id, or a ValueError naming what it must be."""
    if field in _LISTS:
        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
            raise ValueError(f"{field} must be a list of text")
        return native_docs.linked(index_of(root), field, [item for item in value if item.strip()])
    if not isinstance(value, str):
        raise ValueError(f"{field} must be text")
    return value.strip()


def _append(db: Connection, milestone: str, kind: str, payload: Mapping[str, Any]) -> StoredEvent:
    events = EventStore(db.engine)
    return events.append(
        KIND, milestone, events.head_in(db, KIND, milestone), [NewEvent(kind, payload, WRITER, WRITER)], connection=db
    )[0]


def lister(engine: Engines, root: Path) -> MilestoneLister:
    """A board reader of every open milestone, stored or still a file, by ascending number."""
    files = native_milestones.lister(root)

    def listed() -> list[Mapping]:
        if (bound := engine()) is None:
            return files()
        with bound.connect() as db:
            stored = {row.id: _record(row) for row in db.execute(select(milestones))}
        held = [record for record in stored.values() if not record["archived"]]
        found = held + [record for record in files() if record["id"] not in stored]
        return sorted(found, key=lambda record: _number(record["id"]))

    return listed


def reader(engine: Engines, root: Path) -> MilestoneReader:
    """A board reader of one milestone's record, an archived one's included: its row, else its file, else None."""
    files = native_milestones.reader(root)

    def read(milestone: str, /) -> Mapping | None:
        if (bound := engine()) is not None:
            with bound.connect() as db:
                if (row := _row(db, milestone)) is not None:
                    return _record(row)
        return files(milestone)

    return read


def creator(engine: Engines, root: Path) -> MilestoneCreator:
    """A board writer that stores a new milestone under the next id past every stored and filed one."""
    files = native_milestones.creator(root)
    lock = threading.Lock()  # two adds must not both take the same next id

    def create(title: str, details: Mapping[str, Any], /) -> Written:
        if (bound := engine()) is None:
            return files(title, details)
        if not title.strip():
            return Written(False, "a milestone needs a title")
        try:
            if unknown := sorted(details.keys() - {*_TEXTS, *_LISTS}):
                raise ValueError(f"{unknown[0]} is not a milestone detail")
            given = {field: _value(field, value, root) for field, value in details.items()}
        except ValueError as refusal:
            return Written(False, str(refusal))
        with lock, bound.begin() as db:
            stored = max((_number(ident) for ident in db.execute(select(milestones.c.id)).scalars()), default=-1)
            milestone = f"m-{max(stored + 1, _number(native_milestones.next_id(root)))}"
            fields = {
                "id": milestone, "uuid": item_uuid.mint(), "title": title.strip(), "outcome": "", "description": "",
                "retro": RETRO_MARKER, "specs": [], "adrs": [], **given,
            }
            written = _append(db, milestone, "milestone-created", fields)
            db.execute(insert(milestones).values(**fields, archived=False, at=written.at, event_id=written.event_id))
        return Written(True, milestone)

    return create


def editor(engine: Engines, root: Path) -> MilestoneEditor:
    """A board writer that applies every change to a stored milestone in one event, or refuses the whole edit."""
    files = native_milestones.editor(root)

    def edit(milestone: str, changes: Mapping[str, Any], /) -> Written:
        if (bound := _stored(engine, milestone)) is None:
            return files(milestone, changes)
        try:
            if unknown := sorted(changes.keys() - {"title", *_TEXTS, *_LISTS}):
                raise ValueError(f"{unknown[0]} is not an editable field")
            if "title" in changes and (not isinstance(changes["title"], str) or not changes["title"].strip()):
                raise ValueError("title must be text that is not blank")
            fields = {field: _value(field, value, root) for field, value in changes.items()}
        except ValueError as refusal:
            return Written(False, f"{milestone}: {refusal}")
        _write(bound, milestone, "milestone-edited", fields, fields)
        return Written(True, f"Updated milestone {milestone}")

    return edit


def archiver(engine: Engines, root: Path, holding: Callable[[Collection[str]], list[str] | None]) -> MilestoneArchiver:
    """A board writer that archives a stored milestone with its `milestone-archived` event once every task in it is done.

    `holding` answers the open tasks filed under a milestone's id or title, or None while no task can be read: as for a
    milestone file, a stored milestone holding one, or whose tasks cannot be read, is refused and stays open.
    """
    files = native_milestones.archiver(root, holding)

    def archive(milestone: str, /) -> Written:
        if (bound := _stored(engine, milestone)) is None:
            return files(milestone)
        with bound.connect() as db:
            title = _row(db, milestone).title
        if (open_tasks := holding({milestone, title})) is None:
            return Written(False, f"{milestone}: the board reads no task history yet, so it cannot tell its tasks are done")
        if open_tasks:
            return Written(
                False, f"{milestone} holds open tasks {', '.join(open_tasks)}: a milestone is archived once every task in it is done"
            )
        _write(bound, milestone, "milestone-archived", {}, {"archived": True})
        return Written(True, f"Archived milestone {milestone}")

    return archive


def restorer(engine: Engines, root: Path) -> MilestoneRestorer:
    """A board writer that returns an archived stored milestone to the open ones with its `milestone-restored` event."""
    files = native_milestones.restorer(root)

    def restore(milestone: str, /) -> Written:
        if (bound := _stored(engine, milestone)) is None:
            return files(milestone)
        with bound.connect() as db:
            if not _row(db, milestone).archived:
                return Written(False, f"{milestone} is already open")
        _write(bound, milestone, "milestone-restored", {}, {"archived": False})
        return Written(True, f"Restored milestone {milestone}")

    return restore


def reopener(engine: Engines, root: Path) -> Callable[[str], None]:
    """Restores the archived milestone, stored or filed, named by id or title in any case, unless an open one has that
    name: a task in it is open again, and a milestone reads archived only while every task in it is done."""
    files, restore, open_files = native_milestones.reopener(root), restorer(engine, root), native_milestones.lister(root)

    def reopen(name: str) -> None:
        wanted = name.strip().casefold()
        if not wanted or (bound := engine()) is None:
            return files(name)
        with bound.connect() as db:
            rows = list(db.execute(select(milestones)))
        named = [row for row in rows if wanted in {row.id.casefold(), row.title.casefold()}]
        if any(not row.archived for row in named):
            return None
        held = {row.id for row in rows}
        filed = (found for found in open_files() if found["id"] not in held)
        if any(wanted in {str(found["id"]).casefold(), str(found["title"]).casefold()} for found in filed):
            return None
        files(name)
        for row in named:
            restore(row.id)
        return None

    return reopen


def _filled(description: str) -> dict[str, str]:
    return {name: text for name, text in native_milestones.sections(native_milestones.prose(description)).items() if text}


def import_files(bound: Engine, root: Path) -> int:
    """Store each milestone file the store lacks as its row, with a `milestone-imported` event; the count stored.

    A row keeps the file's uuid and, as its `description`, only the prose outside the sections a milestone is read by.
    A milestone another process stored meanwhile is skipped: a reload starts every child together, and each imports.
    """
    imported = 0
    with bound.connect() as db:
        held = set(db.execute(select(milestones.c.id)).scalars())
    for record in native_milestones.filed(root):
        if record["id"] in held:
            continue
        fields = {
            **{field: record[field] for field in _FIELDS},
            "uuid": record["uuid"] or item_uuid.mint(),
            "description": native_milestones.prose(record["description"]),
        }
        try:
            with bound.begin() as db:
                written = _append(db, record["id"], "milestone-imported", {**fields, "archived": record["archived"]})
                db.execute(
                    insert(milestones).values(**fields, archived=record["archived"], at=written.at, event_id=written.event_id)
                )
        except (StaleVersion, IntegrityError):
            continue
        imported += 1
    return imported


def compare(bound: Engine, root: Path) -> dict[str, Any]:
    """Each milestone file against its stored record: `files`, `equal`, `differing` (a milestone to the fields its row
    and its file disagree on, `missing` for a file with no row) and `described` (a milestone to the sections its
    description keeps, `Description` naming the prose before the first heading). A row edited since its import differs;
    a spec or ADR link is compared as the doc id it names, as the row reads it.
    """
    files = native_milestones.filed(root)
    with bound.connect() as db:
        rows = {row.id: _record(row) for row in db.execute(select(milestones))}
    differing: dict[str, list[str]] = {}
    described: dict[str, list[str]] = {}
    for record in files:
        if kept := _filled(record["description"]):
            described[record["id"]] = [name or "Description" for name in kept]
        if (row := rows.get(record["id"])) is None:
            differing[record["id"]] = ["missing"]
            continue
        filed = {**record, **{field: upcast(record[field]) for field in _LISTS}}
        fields = [field for field in _COMPARED if row[field] != filed[field]]
        fields += ["description"] if _filled(row["description"]) != kept else []
        if fields:
            differing[record["id"]] = fields
    return {"files": len(files), "equal": len(files) - len(differing), "differing": differing, "described": described}


def _stored(engine: Engines, milestone: str) -> Engine | None:
    """The attached engine when it holds `milestone`'s row; None sends the write to its file."""
    if (bound := engine()) is None:
        return None
    with bound.connect() as db:
        return bound if _row(db, milestone) is not None else None


def _write(bound: Engine, milestone: str, kind: str, payload: Mapping[str, Any], values: Mapping[str, Any]) -> None:
    with bound.begin() as db:
        written = _append(db, milestone, kind, payload)
        db.execute(
            update(milestones)
            .where(milestones.c.id == milestone)
            .values(**values, at=written.at, event_id=written.event_id)
        )
