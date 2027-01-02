"""The native board's documents: the store's `documents` rows, one per doc file, each owned by one task or milestone,
and the reads and writes of them.

A path is relative to the board's root, so `docs/` or `archive/docs/` says whether the doc is archived. Nothing here
reads a doc file: a lookup is a query, so a moved doc of any file type is found by its id.
"""

import json
import sys
from collections import Counter
from collections.abc import Collection, Iterable, Mapping, Sequence
from datetime import datetime
from functools import cache
from pathlib import Path
from typing import Any, NamedTuple

import _starpulse_board
from sqlalchemy import Engine, Integer, bindparam, case, cast, column, func, or_, select, table, tuple_, update

from starpulse.board.adapters.sql_filter import conditions
from starpulse.contracts.documents.doc_links import LISTED
from starpulse.contracts.requests.filters import Term
from starpulse.contracts.requests.writer import writer
from starpulse.event_log.database.pinned import connected, writing
from starpulse.event_log.log import events
from starpulse.event_log.schema.tables import documents, milestones

ARCHIVE = "archive/docs/"
#: A row with a file: a list's own rows are read under their parent alone, and no older list of docs names them.
_FILED = ~documents.c.path.startswith(LISTED)
#: The filter fields whose `=` confines a read to named docs or parents, which then answers a list's own rows too.
_ONE_PARENT_OR_DOC = ("id", "taskId", "milestoneId")
#: A task's docs, and a milestone's: built once, as a task's record reads them on every Detail read.
_OF_TASK, _OF_MILESTONE = (
    select(documents.c.key).where(owner == bindparam("owner"), _FILED).order_by(documents.c.path)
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
    #: The UUID of the task or milestone that owns the doc, exactly one of them, which no later write changes.
    task_id: str | None = None
    milestone_id: str | None = None
    #: What a `reference` cites, exactly one of the three; every one None for another type.
    target_path: str | None = None
    target_url: str | None = None
    target_document_id: str | None = None
    #: The owner's key (`TASK-N`, `m-N`), read with the row and never written.
    task: str | None = None
    milestone: str | None = None
    #: Who created and last changed the row, and when and why it was archived: read with it and written by `put` alone.
    created_by: str = ""
    updated_by: str = ""
    archived_on: datetime | None = None
    archive_reason: str | None = None
    #: The row's UUID, which every doc has whatever its file type; read with the row and never written.
    uuid: str = ""
    #: The text of a list's `other` row, which has no file; read off its owner's lists with the row and never written.
    listed_body: str = ""


def _read_rows(db, rows: Iterable[Sequence[Any]]) -> list[Entry]:
    """`rows` as entries, a list's `other` row given its text."""
    entries = [Entry(*row) for row in rows]
    return [
        entry._replace(listed_body=_starpulse_board.listed_body(db, entry.uuid))
        if entry.type == "other" and entry.path.startswith(LISTED)
        else entry
        for entry in entries
    ]


#: The highest number a `doc-N` key holds, read in SQL: a key with anything but digits after `doc-` is no number.
_HIGHEST = (
    'SELECT max(CAST(substr("key", 5) AS INTEGER)) FROM "documents" WHERE "key" LIKE \'doc-%\''
    " AND substr(\"key\", 5) != '' AND substr(\"key\", 5) NOT GLOB '*[^0-9]*'"
)
#: The key, title, type and UUID of the doc each name of `:docs` names, as `_best` ranks its rows: by path, key or UUID
#: first, then by a name its file holds, an open one first. Those names are scanned only for one no row has otherwise.
_TITLED = (
    'SELECT json_group_array(json_array(d."key", d."title", d."type", d."id") ORDER BY asked.key) '
    'FROM json_each(:docs) AS asked JOIN "documents" AS d ON d."id" = coalesce('
    # ranked in columns of a derived table: SQLite 3.46 finds no `asked` in a correlated subquery's ORDER BY
    '(SELECT "id" FROM (SELECT c."id", c."path", c."path" GLOB \'archive/docs/*\' AS archived, '
    "c.\"path\" NOT IN ('docs/' || asked.value, 'archive/docs/' || asked.value) AS by_key "
    'FROM "documents" AS c WHERE (c."key" = asked.value OR c."id" = asked.value '
    "OR c.\"path\" IN ('docs/' || asked.value, 'archive/docs/' || asked.value)) "
    f"AND c.\"path\" NOT LIKE '{LISTED}%') "  # a doc id a list's text names is never a list's own row
    'ORDER BY archived, by_key, "path" LIMIT 1), '
    "(SELECT c.\"id\" FROM \"documents\" AS c WHERE instr(' ' || c.\"names\" || ' ', ' ' || asked.value || ' ') "
    'ORDER BY c."path" GLOB \'archive/docs/*\', c."path" LIMIT 1))'
)
#: The fields a write sends, in the order `Entry` declares them.
_STORED = Entry._fields[: Entry._fields.index("task")]  # what follows is read with a row and never written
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
            return _read_rows(db, db.execute(_query(clauses, ordered, offset, limit)).all())

    def holding(self, docs: Collection[str]) -> dict[str, list[Entry]]:
        """The rows each of `docs` names, best first, on one connection: by path (the record's `path`), id or UUID, an
        open one before an archived one and a path before an id; then by a name its file holds. A `names` match scans
        every row, so only a doc with no open row by the others is looked for among them."""
        asked = list(dict.fromkeys(docs))
        if self.engine is None:
            return {doc: [] for doc in asked}
        rows: list[Entry] = []
        with connected(self.engine) as db:
            for start in range(0, len(asked), _MATCHED):
                chunk = asked[start : start + _MATCHED]
                paths = [prefix + doc for doc in chunk for prefix in ("docs/", ARCHIVE)]
                named = or_(documents.c.path.in_(paths), documents.c.key.in_(chunk), documents.c.id.in_(chunk))
                rows += _read_rows(db, db.execute(_query((named,))).all())
            unopened = [doc for doc in asked if not any(_open_named(doc, row) for row in rows)]
            for start in range(0, len(unopened), _MATCHED):
                chunk = unopened[start : start + _MATCHED]
                named = or_(*(documents.c.names.contains(doc, autoescape=True) for doc in chunk))
                rows += _read_rows(db, db.execute(_query((named,))).all())
        return {doc: _best(doc, rows) for doc in asked}

    def titled(self, docs: Sequence[str]) -> list[dict[str, str]]:
        """The `id`, `title`, `type` and `uuid` of the doc each of `docs` names, as `holding` finds it, in that order,
        one statement and no file read; none for an id naming no doc."""
        if self.engine is None:
            return []
        with connected(self.engine) as db:
            found = db.exec_driver_sql(_TITLED, {"docs": json.dumps(list(docs))}).scalar_one()
        return [{"id": key, "title": title, "type": kind, "uuid": uuid} for key, title, kind, uuid in json.loads(found)]

    def entries(self) -> list[Entry]:
        return self._rows()

    def of_type(self, kind: str, offset: int, limit: int) -> tuple[list[Entry], int]:
        """The page of the docs of type `kind`, an open one before an archived one, then by path, and how many there are."""
        if self.engine is None:
            return [], 0
        matches = (documents.c.type == kind, _FILED)
        with connected(self.engine) as db:
            total = db.execute(select(func.count()).select_from(documents).where(*matches)).scalar_one()
        return self._rows(*matches, ordered=True, offset=offset, limit=limit), total

    def page(
        self, groups: list[list[Term]], after: tuple[int, str] | None, limit: int
    ) -> tuple[list[tuple[tuple[int, str], Entry]], int]:
        """The first `limit` docs the terms of `groups` (`type`, `id`, `archived`, and the owner's `taskId` or
        `milestoneId`) keep that follow `after`, each at its place (its number and row id), by place, and how many they
        keep; an `id` names a doc as `holding` finds it."""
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
                "taskId": lambda value: documents.c.task_id == value,
                "milestoneId": lambda value: documents.c.milestone_id == value,
            },
        )
        if not any(all(term.field in _ONE_PARENT_OR_DOC and term.op == "=" for term in group) for group in groups):
            kept.append(_FILED)  # the board-wide list
        following = [tuple_(number, documents.c.id) > after] if after else []
        query = _query([*kept, *following]).add_columns(number, documents.c.id)
        with connected(self.engine) as db:
            total = db.execute(select(func.count()).select_from(documents).where(*kept)).scalar_one()
            rows = db.execute(query.order_by(number, documents.c.id).limit(limit)).all()
            entries = _read_rows(db, [row[:-2] for row in rows])
        return [((row[-2], row[-1]), entry) for row, entry in zip(rows, entries, strict=True)], total

    def counts(self) -> Counter[str]:
        """The open docs by type."""
        return Counter(entry.type for entry in self._rows(documents.c.path.like("docs/%"), _FILED))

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

    def set_names(self, entries: Iterable[Entry]) -> None:
        """Give each entry's path its `names`; a path with no row, its doc moved since the entry was read, gets none."""
        if self.engine is None:
            raise OSError("the doc index is not open")
        named = update(documents).where(documents.c.path == bindparam("at")).values(names=bindparam("held"))
        with self.engine.begin() as db:
            db.execute(named, [{"at": entry.path, "held": entry.names} for entry in entries])

    def put(
        self,
        entries: Iterable[Entry],
        replacing: str | None = None,
        *,
        filed: Mapping[str, Any] | None = None,
        reason: str | None = None,
        single_spec: bool = False,
    ) -> Mapping[str, Any] | None:
        """Write the rows of `entries`, each replacing the row of its path; `replacing` names a path whose row goes in the
        same transaction, so a doc that moved or renamed has one row at every moment. A row keeps the `created_by` of
        the one it replaces and names the request's writer as `updated_by`. `filed` is a create's, which the write rules
        answer `{held}` or `{taken}` without writing (`PutDocs`); OSError for a write the writer did not keep. A row
        moving from `docs/` to the archive takes that time as `archived_on` and `reason` as `archive_reason`, which it
        keeps there, and raises the doc's `ARCHIVED` event in the same transaction. With `single_spec`, an open
        `specification` of a milestone that has another one is answered `{spec}` and nothing is written."""
        if self.engine is None:
            raise OSError("the doc index is not open")
        rows = [{field: getattr(entry, field) for field in _STORED} for entry in entries]
        archived = _archived(rows, replacing)
        answer = _saved(self.engine, rows, replacing, filed, archived, reason, single_spec)
        return answer if isinstance(answer, dict) else None


def _archived(rows: list[dict[str, Any]], replacing: str | None) -> dict[str, Any] | None:
    """The fields of the archive event of a put that moves a doc from `docs/` into the archive, else None."""
    if not (replacing and replacing.startswith("docs/") and rows and rows[0]["path"].startswith(ARCHIVE)):
        return None
    return events.fields_of(events.DOCS, events.ARCHIVED, actor="starpulse", run=rows[0]["key"])


def _query(clauses: Collection, ordered: bool = False, offset: int = 0, limit: int | None = None):
    stamps = (
        documents.c.created_by,
        documents.c.updated_by,
        documents.c.archived_on,
        documents.c.archive_reason,
    )
    read = (*(documents.c[field] for field in _STORED), _TASK_KEY, _MILESTONE_KEY, *stamps, documents.c.id)
    query = select(*read).where(*clauses)
    if ordered:  # an open doc before an archived one, then by path
        query = query.order_by(case((documents.c.path.like(f"{ARCHIVE}%"), 1), else_=0), documents.c.path)
    if limit is not None:  # an asked page may exceed what the store's 64-bit OFFSET and LIMIT take
        query = query.offset(min(offset, sys.maxsize)).limit(min(limit, sys.maxsize))
    return query


def _saved(
    engine: Engine,
    rows: list[dict[str, Any]],
    replacing: str | None,
    filed: Mapping[str, Any] | None,
    archived: dict[str, Any] | None,
    reason: str | None,
    single_spec: bool,
) -> Any:
    """What the write of the rows answered, made by the store's writer or here by its rules."""
    from starpulse.event_log.writer import client  # noqa: PLC0415 -- loading a native board loads no pydantic
    from starpulse.event_log.writer.writes import PutDocs  # noqa: PLC0415 -- same

    write = PutDocs(
        rows=rows,
        replacing=replacing,
        by=writer(),
        filed=None if filed is None else dict(filed),
        archived=archived,
        reason=reason,
        single_spec=single_spec,
    )
    try:
        if (answer := client.send(engine.url.database, write)) is not None:
            return answer
        with writing(engine) as db:
            return json.loads(_starpulse_board.put_docs(db, write.model_dump_json()))
    except (client.WriteFailed, ValueError) as refusal:  # `ValueError` is a rule's refusal, by either path
        raise OSError(str(refusal)) from refusal


def _open_named(doc: str, row: Entry) -> bool:
    return not row.path.startswith(ARCHIVE) and (doc in (row.key, row.uuid) or row.path == "docs/" + doc)


def _best(doc: str, rows: list[Entry]) -> list[Entry]:
    """The rows of `rows` that `doc` names, once each: those by path, id or UUID first, then by a name its file holds."""
    paths = ("docs/" + doc, ARCHIVE + doc)
    named = sorted(
        (row for row in rows if doc in (row.key, row.uuid) or row.path in paths),
        key=lambda row: (row.path.startswith(ARCHIVE), row.path not in paths, row.path),
    )
    former = sorted(
        (row for row in rows if doc in (row.names or "").split()),
        key=lambda row: (row.path.startswith(ARCHIVE), row.path),
    )
    return list(dict.fromkeys(named + former))


@cache
def index_of(root: Path) -> DocIndex:
    """The one doc index of the board at `root`, which the board's writers and a task's references share."""
    return DocIndex(root)
