"""The native board's documents: the store's `documents` rows, one per doc file, each owned by one task or milestone,
and the reads and writes of them.

A path is relative to the board's root, so `docs/` or `archive/docs/` says whether the doc is archived. Nothing here
reads a doc file: a lookup is a query, so a moved doc of any file type is found by its id.
"""

import json
import sys
import time
import uuid
from collections import Counter
from collections.abc import Collection, Iterable, Mapping
from datetime import datetime
from functools import cache
from pathlib import Path
from typing import Any, NamedTuple

from sqlalchemy import (
    Engine,
    Integer,
    bindparam,
    case,
    cast,
    column,
    delete,
    func,
    insert,
    or_,
    select,
    table,
    tuple_,
    update,
)

from starpulse.board.adapters.sql_filter import conditions
from starpulse.contracts.filters import Term
from starpulse.contracts.writer import writer
from starpulse.event_log import changes, events
from starpulse.event_log.pinned import connected, writing
from starpulse.event_log.store.event_store import UUID
from starpulse.event_log.tables import documents, milestones, uuid_floor

ARCHIVE = "archive/docs/"
#: A task's docs, and a milestone's: built once, as a task's record reads them on every Detail read.
_OF_TASK, _OF_MILESTONE = (
    select(documents.c.key).where(owner == bindparam("owner")).order_by(documents.c.path)
    for owner in (documents.c.task_id, documents.c.milestone_id)
)
#: How many ids one statement matches: each id's `names` match is a term of one OR, and SQLite parses at most 1000 deep.
_MATCHED = 200


def _numbered(docs: Iterable[str]) -> list[str]:
    """Each of `docs` once, by number then the order given."""
    return sorted(dict.fromkeys(docs), key=lambda doc: int(doc.removeprefix("doc-") or 0))


class Entry(NamedTuple):
    path: str
    #: The doc's id as its front matter and its paths name it, `doc-N`; the row's own `id` is a UUID.
    key: str
    title: str
    type: str
    #: The doc's UUID and former ids, space-separated; None for a row whose file no start has read for them.
    names: str | None = ""
    #: The UUID of the task or milestone that owns the doc, exactly one of them.
    task_id: str | None = None
    milestone_id: str | None = None
    #: The owner's key (`TASK-N`, `m-N`), read with the row and never written.
    task: str | None = None
    milestone: str | None = None
    #: Who created and last changed the row, and when it was archived: read with it and written by `put` alone.
    created_by: str = ""
    updated_by: str = ""
    archived_on: datetime | None = None


#: The highest number a `doc-N` key holds, read in SQL: a key with anything but digits after `doc-` is no number.
_HIGHEST = (
    'SELECT max(CAST(substr("key", 5) AS INTEGER)) FROM "documents" WHERE "key" LIKE \'doc-%\''
    " AND substr(\"key\", 5) != '' AND substr(\"key\", 5) NOT GLOB '*[^0-9]*'"
)
#: `owned_by`, as fixed SQL: each open of a task runs it, and building the statement costs many times running it.
_OWNED = (
    'SELECT "task_id", "key" FROM "documents" WHERE "task_id" IN (SELECT value FROM json_each(:tasks)) ORDER BY "path"'
)
_STORED = ("path", "key", "title", "type", "names", "task_id", "milestone_id")
#: The task read model's key and UUID columns, read without its table, which only the read model imports.
_TASKS = table("tasks", column("key"), column("id"))
_TASK_KEY = select(_TASKS.c.key).where(_TASKS.c.id == documents.c.task_id).scalar_subquery()
_MILESTONE_KEY = select(milestones.c.key).where(milestones.c.id == documents.c.milestone_id).scalar_subquery()


class DocIndex:
    """The doc index of the board at `root`, backed by the store once `engine` is set when the board attaches its log."""

    def __init__(self, root: Path, engine: Engine | None = None) -> None:
        self.root = root
        self.engine = engine

    def _rows(self, *clauses, ordered: bool = False, offset: int = 0, limit: int | None = None) -> list[Entry]:
        if self.engine is None:
            return []
        with connected(self.engine) as db:
            return [Entry._make(row) for row in db.execute(_query(clauses, ordered, offset, limit))]

    def holding(self, docs: Collection[str]) -> dict[str, list[Entry]]:
        """The rows each of `docs` names, best first, on one connection: by path (the record's `path`) or id, an open one
        before an archived one and a path before an id; then by UUID or former id. A `names` match scans every row, so
        only a doc with no open row by path or id is looked for among them."""
        asked = list(dict.fromkeys(docs))
        if self.engine is None:
            return {doc: [] for doc in asked}
        rows: list[Entry] = []
        with connected(self.engine) as db:
            for start in range(0, len(asked), _MATCHED):
                chunk = asked[start : start + _MATCHED]
                paths = [prefix + doc for doc in chunk for prefix in ("docs/", ARCHIVE)]
                named = or_(documents.c.path.in_(paths), documents.c.key.in_(chunk))
                rows += (Entry._make(row) for row in db.execute(_query((named,))))
            unopened = [doc for doc in asked if not any(_open_named(doc, row) for row in rows)]
            for start in range(0, len(unopened), _MATCHED):
                chunk = unopened[start : start + _MATCHED]
                named = or_(*(documents.c.names.contains(doc, autoescape=True) for doc in chunk))
                rows += (Entry._make(row) for row in db.execute(_query((named,))))
        return {doc: _best(doc, rows) for doc in asked}

    def entries(self) -> list[Entry]:
        return self._rows()

    def of_type(self, kind: str, offset: int, limit: int) -> tuple[list[Entry], int]:
        """The page of the docs of type `kind`, an open one before an archived one, then by path, and how many there are."""
        if self.engine is None:
            return [], 0
        matches = documents.c.type == kind
        with connected(self.engine) as db:
            total = db.execute(select(func.count()).select_from(documents).where(matches)).scalar_one()
        return self._rows(matches, ordered=True, offset=offset, limit=limit), total

    def page(
        self, groups: list[list[Term]], after: tuple[int, str] | None, limit: int
    ) -> tuple[list[tuple[tuple[int, str], Entry]], int]:
        """The first `limit` docs the terms of `groups` (`type`, `id`, `archived`) keep that follow `after`, each at its
        place (its number and row id), by place, and how many they keep; an `id` names a doc as `holding` finds it."""
        if self.engine is None:
            return [], 0
        ids = {term.value for group in groups for term in group if term.field == "id"}
        keys = {name: found[0].key if found else name for name, found in self.holding(ids).items()}
        number = cast(func.substr(documents.c.key, 5), Integer)
        kept = conditions(
            groups,
            {
                "type": lambda value: documents.c.type == value,
                "id": lambda value: documents.c.key == keys[str(value)],
                "archived": lambda value: documents.c.path.startswith(ARCHIVE) == value,
            },
        )
        following = [tuple_(number, documents.c.id) > after] if after else []
        query = _query([*kept, *following]).add_columns(number, documents.c.id)
        with connected(self.engine) as db:
            total = db.execute(select(func.count()).select_from(documents).where(*kept)).scalar_one()
            rows = db.execute(query.order_by(number, documents.c.id).limit(limit)).all()
        return [((row[-2], row[-1]), Entry._make(row[:-2])) for row in rows], total

    def counts(self) -> Counter[str]:
        """The open docs by type."""
        return Counter(entry.type for entry in self._rows(documents.c.path.like("docs/%")))

    def highest(self) -> int:
        """The number of the highest id the index holds, archived docs included."""
        if self.engine is None:
            return 0
        with connected(self.engine) as db:
            return int(db.exec_driver_sql(_HIGHEST).scalar() or 0)

    def owned(self, owner: str, *, milestone: bool = False) -> list[str]:
        """The ids of the docs the task or milestone with UUID `owner` owns, open and archived, by number then path."""
        if self.engine is None:
            return []
        with connected(self.engine) as db:
            rows = db.execute(_OF_MILESTONE if milestone else _OF_TASK, {"owner": owner}).scalars()
            return _numbered(rows)

    def owned_by(self, tasks: Collection[str]) -> dict[str, list[str]]:
        """`owned` of each Task UUID in `tasks` that owns a doc, read in one statement."""
        if self.engine is None:
            return {}
        held: dict[str, list[str]] = {}
        with connected(self.engine) as db:
            for task, doc in db.exec_driver_sql(_OWNED, {"tasks": json.dumps(list(tasks))}):
                held.setdefault(task, []).append(doc)
        return {task: _numbered(docs) for task, docs in held.items()}

    def uuid_of(self, owner: str, *, milestone: bool = False) -> str | None:
        """The UUID of the task `TASK-N` or the milestone `m-N` that `owner` names, None when there is none."""
        if self.engine is None:
            return None
        found = (
            select(milestones.c.id).where(milestones.c.key == owner)
            if milestone
            else select(_TASKS.c.id).where(_TASKS.c.key == owner)
        )
        with connected(self.engine) as db:
            return db.execute(found).scalar()

    def filed_again(
        self, title: str, owner: tuple[str | None, str | None], since: float, besides: Collection[str]
    ) -> str | None:
        """The id of the first open doc filed as `title` since `since` and owned by `owner`, a task's UUID or a
        milestone's beside None, one `besides` names left out, or None. A row's UUIDv7 says when it was filed."""
        if self.engine is None:
            return None
        task_id, milestone_id = owner
        found = select(documents.c.key).where(
            documents.c.id >= uuid_floor(since),
            func.substr(documents.c.id, 15, 1) == "7",  # an imported doc's UUIDv5 carries no time, and may sort above
            documents.c.title == title,
            documents.c.task_id == task_id,
            documents.c.milestone_id == milestone_id,
            documents.c.path.like("docs/%"),
            documents.c.key.not_in(list(besides)),
        )
        with connected(self.engine) as db:
            return db.execute(found.order_by(documents.c.id).limit(1)).scalar()

    def set_names(self, entries: Iterable[Entry]) -> None:
        """Give each entry's path its `names`; a path with no row, its doc moved since the entry was read, gets none."""
        if self.engine is None:
            raise OSError("the doc index is not open")
        named = update(documents).where(documents.c.path == bindparam("at")).values(names=bindparam("held"))
        with self.engine.begin() as db:
            db.execute(named, [{"at": entry.path, "held": entry.names} for entry in entries])

    def routed(self) -> bool:
        """Whether the store's writer writes this index's rows."""
        from starpulse.event_log.writer import client  # noqa: PLC0415 -- loading a native board loads no pydantic

        return self.engine is not None and client.routes(self.engine.url.database)

    def put(
        self, entries: Iterable[Entry], replacing: str | None = None, *, filed: Mapping[str, Any] | None = None
    ) -> Mapping[str, Any] | None:
        """Write the rows of `entries`, each replacing the row of its path; `replacing` names a path whose row goes in the
        same transaction, so a doc that moved or renamed has one row at every moment. A row keeps the `created_by` of
        the one it replaces and names the request's writer as `updated_by`. `filed` is a create's, which the store's
        writer answers `{held}` or `{taken}` without writing (`PutDocs`); OSError for a write the writer did not keep.
        A row moving from `docs/` to the archive takes that time as `archived_on`, which it keeps there, and raises the
        doc's `ARCHIVED` event in the same transaction."""
        if self.engine is None:
            raise OSError("the doc index is not open")
        rows = [{field: getattr(entry, field) for field in _STORED} for entry in entries]
        archived = _archived(rows, replacing)
        if self.routed() and (answer := _put_by_writer(self.engine, rows, replacing, filed, archived)) is not None:
            return answer if isinstance(answer, dict) else None
        gone = [row["path"] for row in rows] + ([replacing] if replacing is not None else [])
        with writing(self.engine) as db:
            c = documents.c
            stored = select(c.path, c.id, c.created_by, c.archived_on).where(c.path.in_(gone))
            replaced = {path: (key, owner, since) for path, key, owner, since in db.execute(stored)}
            held = {path: key for path, (key, *_) in replaced.items()}
            by = writer()
            db.execute(delete(documents).where(documents.c.path.in_(gone)))
            if rows:
                named = {row["path"]: _named(row) for row in rows}
                taken = set(db.execute(select(documents.c.id).where(documents.c.id.in_(named.values()))).scalars())
                inserted = []
                for row in rows:
                    chosen = _id(named[row["path"]], row, held, replacing, taken)
                    taken.add(chosen)
                    lost = named[row["path"]]  # when another row holds that UUID, this row names its own id instead
                    if lost and lost != chosen:
                        row = row | {
                            "names": " ".join(chosen if name == lost else name for name in row["names"].split())
                        }
                    before = replaced.get(row["path"]) or replaced.get(replacing or "")
                    owners = {"created_by": before[1] if before else by, "updated_by": by}
                    since = None
                    if row["path"].startswith(ARCHIVE):
                        since = time.time() if archived else before and before[2]
                    inserted.append(row | owners | {"id": chosen, "archived_on": since})
                db.execute(insert(documents), inserted)
            if archived:
                changes.raise_change(db, events.STREAM, archived)


def _archived(rows: list[dict[str, Any]], replacing: str | None) -> dict[str, Any] | None:
    """The fields of the archive event of a put that moves a doc from `docs/` into the archive, else None."""
    if not (replacing and replacing.startswith("docs/") and rows and rows[0]["path"].startswith(ARCHIVE)):
        return None
    return events.fields_of(events.DOCS, events.ARCHIVED, actor="starpulse", run=rows[0]["key"])


def _query(clauses: Collection, ordered: bool = False, offset: int = 0, limit: int | None = None):
    stamps = (documents.c.created_by, documents.c.updated_by, documents.c.archived_on)
    query = select(*(documents.c[field] for field in _STORED), _TASK_KEY, _MILESTONE_KEY, *stamps).where(*clauses)
    if ordered:  # an open doc before an archived one, then by path
        query = query.order_by(case((documents.c.path.like(f"{ARCHIVE}%"), 1), else_=0), documents.c.path)
    if limit is not None:  # an asked page may exceed what the store's 64-bit OFFSET and LIMIT take
        query = query.offset(min(offset, sys.maxsize)).limit(min(limit, sys.maxsize))
    return query


def _put_by_writer(
    engine: Engine,
    rows: list[dict[str, Any]],
    replacing: str | None,
    filed: Mapping[str, Any] | None,
    archived: dict[str, Any] | None,
) -> Any:
    """What the store's writer answered for the rows, None when no writer holds the store."""
    from starpulse.event_log.writer import client  # noqa: PLC0415 -- loading a native board loads no pydantic
    from starpulse.event_log.writer.writes import PutDocs  # noqa: PLC0415 -- same

    write = PutDocs(
        rows=rows,
        replacing=replacing,
        by=writer(),
        filed=None if filed is None else dict(filed),
        archived=archived,
    )
    try:
        return client.send(engine.url.database, write)
    except (client.WriteFailed, client.WriteInvalid) as refusal:
        raise OSError(str(refusal)) from refusal


def _open_named(doc: str, row: Entry) -> bool:
    return not row.path.startswith(ARCHIVE) and (row.key == doc or row.path == "docs/" + doc)


def _best(doc: str, rows: list[Entry]) -> list[Entry]:
    """The rows of `rows` that `doc` names, once each: those by path or id first, then those by UUID or former id."""
    paths = ("docs/" + doc, ARCHIVE + doc)
    named = sorted(
        (row for row in rows if row.key == doc or row.path in paths),
        key=lambda row: (row.path.startswith(ARCHIVE), row.path not in paths, row.path),
    )
    former = sorted(
        (row for row in rows if doc in (row.names or "").split()),
        key=lambda row: (row.path.startswith(ARCHIVE), row.path),
    )
    return list(dict.fromkeys(named + former))


def _named(row: dict[str, str | None]) -> str | None:
    return next((token for token in (row["names"] or "").split() if UUID.fullmatch(token)), None)


def _id(
    named: str | None, row: dict[str, str | None], held: dict[str, str], replacing: str | None, taken: set[str]
) -> str:
    """The row's UUID: the one its `names` hold unless another row has it, else that of the row it replaces, else a new one."""
    for candidate in (named, held.get(row["path"] or ""), held.get(replacing or "")):
        if candidate and candidate not in taken:
            return candidate
    return str(uuid.uuid7())


@cache
def index_of(root: Path) -> DocIndex:
    """The one doc index of the board at `root`, which the board's writers and a task's references share."""
    return DocIndex(root)
