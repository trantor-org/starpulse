"""The native board's doc index: the store's `doc_index` rows, one per doc file, and the reads and writes of them.

A path is relative to the board's root, so `docs/` or `archive/docs/` says whether the doc is archived. Nothing here
reads a doc file: a lookup is a query, so a moved doc of any file type is found by its id.
"""

import sys
import uuid
from collections import Counter
from collections.abc import Iterable, Iterator
from functools import cache
from pathlib import Path
from typing import NamedTuple

from sqlalchemy import Engine, bindparam, case, delete, func, insert, or_, select, update

from starpulse.event_log.store.event_store import UUID
from starpulse.event_log.tables import doc_index

ARCHIVE = "archive/docs/"


class Entry(NamedTuple):
    path: str
    #: The doc's id as its front matter and its paths name it, `doc-N`; the row's own `id` is a UUID.
    key: str
    title: str
    type: str
    #: The doc's UUID and former ids, space-separated; None for a row whose file no start has read for them.
    names: str | None = ""


class DocIndex:
    """The doc index of the board at `root`, backed by the store once `engine` is set when the board attaches its log."""

    def __init__(self, root: Path, engine: Engine | None = None) -> None:
        self.root = root
        self.engine = engine

    def _rows(self, *clauses, ordered: bool = False, offset: int = 0, limit: int | None = None) -> list[Entry]:
        if self.engine is None:
            return []
        query = select(*(doc_index.c[field] for field in Entry._fields)).where(*clauses)
        if ordered:  # an open doc before an archived one, then by path
            query = query.order_by(case((doc_index.c.path.like(f"{ARCHIVE}%"), 1), else_=0), doc_index.c.path)
        if limit is not None:  # an asked page may exceed what the store's 64-bit OFFSET and LIMIT take
            query = query.offset(min(offset, sys.maxsize)).limit(min(limit, sys.maxsize))
        with self.engine.connect() as db:
            return [Entry._make(row) for row in db.execute(query)]

    def filed(self, doc: str) -> list[Entry]:
        """The rows `doc` names by path (the record's `path`) or id, open and archived."""
        paths = ("docs/" + doc, ARCHIVE + doc)
        return self._rows(or_(doc_index.c.path.in_(paths), doc_index.c.key == doc))  # one query, both indexes

    def holding(self, doc: str) -> Iterator[Entry]:
        """The docs `doc` names, best first: by path (the record's `path`) or id, an open one before an archived one and a
        path before an id; then by UUID or former id, which is asked of the store only once none of those is taken."""
        paths = ("docs/" + doc, ARCHIVE + doc)
        rows = self.filed(doc)
        yield from sorted(rows, key=lambda row: (row.path.startswith(ARCHIVE), row.path not in paths, row.path))
        rows = self._rows(doc_index.c.names.contains(doc, autoescape=True), ordered=True)
        yield from (row for row in rows if doc in (row.names or "").split())

    def entries(self) -> list[Entry]:
        return self._rows()

    def of_type(self, kind: str, offset: int, limit: int) -> tuple[list[Entry], int]:
        """The page of the docs of type `kind`, an open one before an archived one, then by path, and how many there are."""
        if self.engine is None:
            return [], 0
        matches = doc_index.c.type == kind
        with self.engine.connect() as db:
            total = db.execute(select(func.count()).select_from(doc_index).where(matches)).scalar_one()
        return self._rows(matches, ordered=True, offset=offset, limit=limit), total

    def counts(self) -> Counter[str]:
        """The open docs by type."""
        return Counter(entry.type for entry in self._rows(doc_index.c.path.like("docs/%")))

    def highest(self) -> int:
        """The number of the highest id the index holds, archived docs included."""
        if self.engine is None:
            return 0
        with self.engine.connect() as db:
            ids = db.execute(select(doc_index.c.key)).scalars()
            numbers = (doc.removeprefix("doc-") for doc in ids)
            return max((int(number) for number in numbers if number.isdigit()), default=0)

    def set_names(self, entries: Iterable[Entry]) -> None:
        """Give each entry's path its `names`; a path with no row, its doc moved since the entry was read, gets none."""
        if self.engine is None:
            raise OSError("the doc index is not open")
        named = update(doc_index).where(doc_index.c.path == bindparam("at")).values(names=bindparam("held"))
        with self.engine.begin() as db:
            db.execute(named, [{"at": entry.path, "held": entry.names} for entry in entries])

    def put(self, entries: Iterable[Entry], replacing: str | None = None) -> None:
        """Write the rows of `entries`, each replacing the row of its path; `replacing` names a path whose row goes in the
        same transaction, so a doc that moved or renamed has one row at every moment."""
        if self.engine is None:
            raise OSError("the doc index is not open")
        rows = [entry._asdict() for entry in entries]
        gone = [row["path"] for row in rows] + ([replacing] if replacing is not None else [])
        with self.engine.begin() as db:
            held = dict(db.execute(select(doc_index.c.path, doc_index.c.id).where(doc_index.c.path.in_(gone))).all())
            db.execute(delete(doc_index).where(doc_index.c.path.in_(gone)))
            if rows:
                named = {row["path"]: _named(row) for row in rows}
                taken = set(db.execute(select(doc_index.c.id).where(doc_index.c.id.in_(named.values()))).scalars())
                inserted = []
                for row in rows:
                    chosen = _id(named[row["path"]], row, held, replacing, taken)
                    taken.add(chosen)
                    lost = named[row["path"]]  # when another row holds that UUID, this row names its own id instead
                    if lost and lost != chosen:
                        row = row | {
                            "names": " ".join(chosen if name == lost else name for name in row["names"].split())
                        }
                    inserted.append(row | {"id": chosen})
                db.execute(insert(doc_index), inserted)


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
