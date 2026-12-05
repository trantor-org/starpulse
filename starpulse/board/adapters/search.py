"""Search of the board's tasks by meaning, kept in the instance's own database.

The index holds each placed task's id, title, description, acceptance criteria, notes and comments in a plain table
beside the event log. A row is keyed by a rowid derived from the task id, so replacing a task and reading its stored
digest are point lookups, and a task placed again unchanged, as every task is on a restart, writes nothing.

Each task's text is cut into pieces of about `_PIECE_CHARS` (its title alone when it has no other text), and the
embeddings service (`[search] embeddings_url`) makes a vector of each piece prefixed by the title, so words found only
in a note or a comment still find the task. A search embeds the query, ranks every held piece by the bits of its vector
(one sign bit a number, held in memory), and scores the nearest tasks again by the full vectors, a task by its best
piece. Embedding never runs on the feed's path: `index` writes the text row and `embed_pending` (run by
`keep_embedding`) catches the vectors up. A server naming no embeddings service, or one that does not answer, fails the
search with `EmbeddingError` saying so: there is no search by words (the Board Search Ranks by Meaning Alone ADR).
"""

import dataclasses
import hashlib
import http.client
import json
import logging
import os
import re
import threading
import urllib.request
from collections import OrderedDict
from collections.abc import Iterator, Mapping, Sequence
from typing import TYPE_CHECKING

import numpy as np
from opentelemetry import trace
from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import SQLAlchemyError

from starpulse.board.model.search_config import Search
from starpulse.contracts.adapters import BoardTask
from starpulse.event_log.wake import StopEvent

if TYPE_CHECKING:  # annotation only: the event log opens the database stack
    from starpulse.event_log.event_log import EventLog

logger = logging.getLogger(__name__)

_TABLE = "starpulse_task_search"
#: `title_key` is the title casefolded with its spaces collapsed, which a create's duplicate search looks a title up by.
_CREATE = (
    f"CREATE TABLE IF NOT EXISTS {_TABLE} (task_row INTEGER PRIMARY KEY, task TEXT NOT NULL, title TEXT NOT NULL, "
    "description TEXT NOT NULL, criteria TEXT NOT NULL, notes TEXT NOT NULL, comments TEXT NOT NULL, "
    "lane TEXT NOT NULL, digest TEXT NOT NULL, title_key TEXT NOT NULL)"
)
_CREATE_TITLES = f"CREATE INDEX IF NOT EXISTS {_TABLE}_titles ON {_TABLE} (title_key)"
#: The text fields in the order `matches` names them.
_FIELDS = ("task", "title", "description", "criteria", "notes", "comments")
#: The fields cut into pieces, each prefixed by the title when embedded.
_BODY = ("description", "criteria", "notes", "comments")
_SNIPPET_CHARS = 160


def _one_row(select: str, *columns: str) -> str:
    """`select`'s rows, in its order, as one JSON array in one row. `sqlite3` gives up the GIL at every step, and a thread
    asking for it back waits behind the API worker's other runnable threads, up to the interpreter's switch interval
    (0.5 ms there) for each: a search stepping through fifty rows one at a time cost 100 to 200 ms live for 25 ms of work."""
    members = ", ".join(f"'{column}', {column}" for column in columns)
    return f"SELECT json_group_array(json_object({members})) FROM ({select})"


_HELD = text(f"SELECT digest, lane FROM {_TABLE} WHERE task_row = :row")
_RELANE = text(f"UPDATE {_TABLE} SET lane = :lane WHERE task_row = :row")
_UPSERT = text(
    f"INSERT OR REPLACE INTO {_TABLE} (task_row, task, title, description, criteria, notes, comments, lane, digest, "
    "title_key) VALUES (:row, :task, :title, :description, :criteria, :notes, :comments, :lane, :digest, :title_key)"
)
_DELETE = text(f"DELETE FROM {_TABLE} WHERE task_row = :row")
_TITLED = _one_row(
    f"SELECT task, title, lane FROM {_TABLE} WHERE title_key = :key ORDER BY task", "task", "title", "lane"
)
_MATCHED = _one_row(
    f"SELECT {', '.join(_FIELDS)} FROM {_TABLE} WHERE task_row IN (SELECT value FROM json_each(:rows))", *_FIELDS
)
#: A row per piece: its task, which field and character span of it the piece is, the hash of the text embedded (so an
#: unchanged piece keeps its vector when its task changes) and its vector's sign bits, which is all a search holds in
#: memory. `id` only grows (AUTOINCREMENT), so a piece stored again never takes an old row's id: a search tells what
#: changed from the newest id alone. The full vector, as float16, is the row of `_VALUES` under the same id.
_VECTORS = "starpulse_task_vectors"
_CREATE_VECTORS = (
    f"CREATE TABLE IF NOT EXISTS {_VECTORS} (id INTEGER PRIMARY KEY AUTOINCREMENT, task_row INTEGER NOT NULL, "
    "model TEXT NOT NULL, piece INTEGER NOT NULL, field TEXT NOT NULL, start INTEGER NOT NULL, stop INTEGER NOT NULL, "
    "hash TEXT NOT NULL, bits BLOB NOT NULL, UNIQUE (task_row, model, piece))"
)
#: Each embedded task's first piece, which counts the embedded tasks without walking their pieces.
_CREATE_FIRSTS = f"CREATE INDEX IF NOT EXISTS {_VECTORS}_firsts ON {_VECTORS} (model, task_row) WHERE piece = 0"
_VALUES = "starpulse_task_vector_values"
_CREATE_VALUES = f"CREATE TABLE IF NOT EXISTS {_VALUES} (id INTEGER PRIMARY KEY, vector BLOB NOT NULL)"
_DROP_VALUES = text(f"DELETE FROM {_VALUES} WHERE id IN (SELECT id FROM {_VECTORS} WHERE task_row = :row)")
_DROP_VECTORS = text(f"DELETE FROM {_VECTORS} WHERE task_row = :row")
_DROP_OTHER_VALUES = text(f"DELETE FROM {_VALUES} WHERE id IN (SELECT id FROM {_VECTORS} WHERE model != :model)")
_DROP_OTHER_RECIPES = text(f"DELETE FROM {_VECTORS} WHERE model != :model")
#: What a search may filter a task by, a row per task: its labels, each on its own line so a label matches whole, and
#: when it finished (settled, or entered the done lane), NULL while it is open.
_FACETS = "starpulse_task_facets"
_CREATE_FACETS = (
    f"CREATE TABLE IF NOT EXISTS {_FACETS} (task_row INTEGER PRIMARY KEY, labels TEXT NOT NULL, finished_at REAL)"
)
_HELD_FACETS = text(f"SELECT labels, finished_at FROM {_FACETS} WHERE task_row = :row")
_STORE_FACETS = text(
    f"INSERT OR REPLACE INTO {_FACETS} (task_row, labels, finished_at) VALUES (:row, :labels, :finished_at)"
)
_DROP_FACETS = text(f"DELETE FROM {_FACETS} WHERE task_row = :row")
#: How a task is embedded, which keys its vectors with the model: changing it makes every vector again.
_EMBEDDED_TEXT = "title+pieces"
#: Characters of a task's text one piece holds at most (mxbai-embed-large reads 512 tokens), and the pieces a task is
#: cut into at most: the comments of the longest threads past that are not embedded.
_PIECE_CHARS = 2000
_PIECES_MAX = 64
#: The pieces stored after id `newest` whose bits are `:width` bytes, as one row: their tasks, their ids and their bits
#: end to end. As ids only grow, these are every piece stored since the held ones were read (all of them from `newest`
#: 0).
_EMBEDDED_SINCE = (
    "SELECT json_group_array(task_row), json_group_array(id), unhex(group_concat(hex(bits), '')) FROM (SELECT "
    f"task_row, id, bits FROM {_VECTORS} WHERE model = :model AND id > :newest AND length(bits) = :width ORDER BY id)"
)
#: The tasks stored after id `newest` whose bits are of another width, which no search of this width holds.
_ODD_SINCE = (
    f"SELECT json_group_array(DISTINCT task_row) FROM {_VECTORS} "
    "WHERE model = :model AND id > :newest AND length(bits) != :width"
)
#: Of the tasks given nearest first as `[task row, [piece id, ...]]`, those still indexed that pass a search's
#: `_filtered` clause, cut to `:limit`, as one row: their rows in that order, then the given pieces of them still stored
#: whose full vectors are `:width` bytes, `[task, field, start, stop]` a piece, and those vectors end to end. One
#: statement, as each lets a busy thread take the GIL.
_NEAR_KEPT = (
    f"WITH kept AS MATERIALIZED (SELECT near.key AS at, {_TABLE}.task_row AS row, near.value -> 1 AS ids "
    f"FROM json_each(:candidates) AS near JOIN {_TABLE} ON {_TABLE}.task_row = near.value ->> 0 "
    "WHERE 1{filtered} ORDER BY near.key LIMIT :limit) "
    "SELECT (SELECT json_group_array(row) FROM (SELECT row FROM kept ORDER BY at)), "
    "json_group_array(json_array(piece.task_row, piece.field, piece.start, piece.stop)), "
    "unhex(group_concat(hex(value.vector), '')) "
    f"FROM kept JOIN json_each(kept.ids) AS id JOIN {_VECTORS} AS piece ON piece.id = id.value "
    f"JOIN {_VALUES} AS value ON value.id = piece.id WHERE length(value.vector) = :width"
)
_SPAN = "substr({field}, (near.value ->> 2) + 1, (near.value ->> 3) - (near.value ->> 2))"
#: The hits, given as `[task row, field, start, stop]` best first, with the text of the piece each was found by.
_HITS = _one_row(
    "SELECT task, title, lane, CASE near.value ->> 1 "
    + " ".join(f"WHEN '{field}' THEN {_SPAN.format(field=field)}" for field in _BODY)
    + f" ELSE title END AS snippet FROM json_each(:hits) AS near JOIN {_TABLE} ON {_TABLE}.task_row = near.value ->> 0 "
    "ORDER BY near.key",
    "task",
    "title",
    "lane",
    "snippet",
)
#: The tasks that may lack vectors, a row each: a changed task adds itself, storing its pieces removes it, and `open`
#: adds the tasks lacking any, so a pass with nothing to embed reads one empty table, never every task.
_PENDING_TABLE = "starpulse_task_pending"
#: The pending set's size and a sum over it: it moves when a task is marked pending or embedded, so `keep_embedding` wakes
#: for those only. Each row is reduced first: the sum of whole 56-bit rows overflows SQLite's integer.
_PENDING_SIGNAL = f"SELECT count(*), coalesce(sum(task_row % 1000000007), 0) FROM {_PENDING_TABLE}"
_CREATE_PENDING = f"CREATE TABLE IF NOT EXISTS {_PENDING_TABLE} (task_row INTEGER PRIMARY KEY)"
_MARK_PENDING = text(f"INSERT OR IGNORE INTO {_PENDING_TABLE} (task_row) VALUES (:row)")
_CLEAR_PENDING = text(f"DELETE FROM {_PENDING_TABLE} WHERE task_row = :row")
_MARK_UNEMBEDDED = text(
    f"INSERT OR IGNORE INTO {_PENDING_TABLE} (task_row) SELECT task_row FROM {_TABLE} "
    f"WHERE task_row NOT IN (SELECT task_row FROM {_VECTORS} WHERE model = :model AND piece = 0)"
)
_PENDING = text(
    f"SELECT {_TABLE}.task_row AS row, title, {', '.join(_BODY)}, digest FROM {_PENDING_TABLE} CROSS JOIN {_TABLE} "
    f"ON {_TABLE}.task_row = {_PENDING_TABLE}.task_row LIMIT 1"
)
#: The pieces a task holds now, keyed by the hash of their text, so a piece its change left alone is not embedded again.
_HELD_PIECES = text(
    f"SELECT json_group_array(json_array(piece.hash, hex(piece.bits), hex(value.vector))) FROM {_VECTORS} AS piece "
    f"JOIN {_VALUES} AS value ON value.id = piece.id WHERE piece.task_row = :row AND piece.model = :model"
)
#: Takes the task off the pending set only while its text is still what was embedded: its first write, so the check and
#: the pieces stored after it are one step against a writer, and a task replaced since stays pending for the next read.
_CLAIM = text(
    f"DELETE FROM {_PENDING_TABLE} WHERE task_row = :row AND (SELECT digest FROM {_TABLE} WHERE task_row = :row) = :digest"
)
_STORE_PIECE = text(
    f"INSERT INTO {_VECTORS} (task_row, model, piece, field, start, stop, hash, bits) "
    "VALUES (:row, :model, :piece, :field, :start, :stop, :hash, :bits)"
)
_STORE_VALUE = text(
    f"INSERT INTO {_VALUES} (id, vector) SELECT id, :vector FROM {_VECTORS} "
    "WHERE task_row = :row AND model = :model AND piece = :piece"
)
#: The least cosine similarity at which a task is still a hit: under mxbai-embed-large a reworded task's original scores
#: about 0.6 and an unrelated task 0.53 at most.
_RECALL_FLOOR = 0.55
#: Tasks past `limit` a search scores by their full vectors, so a task the bits rank low can still rise into the cut.
_POOL = 50
#: Pieces of a scored task read by their full vectors, its nearest by bits: a task's best piece by bits is its best by
#: vector, or the next.
_READ = 2
#: Pieces the first batch of `_Near.ranked` covers per task a search wants; each further batch covers four times as
#: many. Three cover about twice the tasks wanted (2,000-character pieces, 21,000 tasks), and the filter's cost grows
#: faster than its batch: 300 tasks 0.7 ms, 800 tasks 3 ms.
_FIRST_PIECES = 3
#: Spare rows a read of every piece leaves in the held buffer, as a share of the rows it holds: each piece stored since
#: is appended into them, and only once they run out are the live rows copied to a new buffer.
_SPARE = 0.25
#: The recipe's embedded task count and the table's newest id. Other processes write it (`starpulse worker search`
#: stores pieces, the board worker's fold drops them), and as ids only grow, no write leaves both unchanged: an unchanged
#: pair keeps the held bits without reading one, and a count the held and unheld tasks exceed is a drop.
_SHAPE = (
    f"SELECT (SELECT count(*) FROM {_VECTORS} WHERE model = :model AND piece = 0), "
    f"(SELECT coalesce(max(id), 0) FROM {_VECTORS})"
)
#: Every task the recipe holds pieces for, one JSON row, read when a task's pieces were dropped.
_EMBEDDED_TASKS = f"SELECT json_group_array(task_row) FROM {_VECTORS} WHERE model = :model AND piece = 0"
#: The bytes of one stored piece's bits, which `warm` reads before it knows what a search would ask for.
_WIDTH = f"SELECT length(bits) FROM {_VECTORS} WHERE model = :model LIMIT 1"
_TEXT_LIMIT = 8000
_TIMEOUT = 10.0
#: Seconds each attempt at a search query's vector waits, and the attempts made. A healthy embedder answers in 1 to 3 s
#: and a cold one is quick on retry.
_QUERY_TIMEOUT = 3.5
_QUERY_ATTEMPTS = 2
#: Query vectors kept, least recently used out first, so a repeated query calls nothing.
_QUERY_VECTORS = 256
#: Seconds the reranker is given to score the candidates of one duplicate search.
_RERANK_TIMEOUT = 30.0
#: Seconds `keep_embedding` waits after a failed pass before the next.
_RETRY = 60.0


def _filtered(
    labels: Sequence[str],
    finished_since: float | None,
    before: tuple[str, int] | None = None,
    *,
    row: str = f"{_TABLE}.task_row",
) -> tuple[str, dict]:
    """The condition, ANDed onto a query's WHERE, that keeps the tasks carrying every one of `labels`, not finished
    before `finished_since` (epoch seconds) and, with `before` (a key's prefix and number), of that prefix and a lower
    number, with its parameters; no condition when none narrows. `row` is the outer column compared to `task_row`, in a
    select that carries the `task` column `before` reads."""
    conditions = [f"instr(labels, :label_{at}) > 0" for at in range(len(labels))]
    parameters: dict = {f"label_{at}": f"\n{label}\n" for at, label in enumerate(labels)}
    if finished_since is not None:
        conditions.append("(finished_at IS NULL OR finished_at >= :finished_since)")
        parameters["finished_since"] = finished_since
    clause = (
        f" AND EXISTS (SELECT 1 FROM {_FACETS} WHERE task_row = {row} AND {' AND '.join(conditions)})"
        if conditions
        else ""
    )
    if before is not None:
        clause += (
            " AND substr(task, 1, length(:before_prefix)) = :before_prefix"
            " AND substr(task, length(:before_prefix) + 1) GLOB '[0-9]*'"
            " AND substr(task, length(:before_prefix) + 1) NOT GLOB '*[^0-9]*'"
            " AND CAST(substr(task, length(:before_prefix) + 1) AS INTEGER) < :before_number"
        )
        parameters |= {"before_prefix": f"{before[0]}-", "before_number": before[1]}
    return clause, parameters


def _row(task_id: str) -> int:
    """The index's rowid for a task: 56 bits of its id's hash, so a collision between two tasks of a board is a
    one-in-ten-billion event."""
    return int.from_bytes(hashlib.blake2b(task_id.encode(), digest_size=7).digest(), "big")


def _title_key(title: str) -> str:
    return " ".join(title.casefold().split())


def _unit(vectors: np.ndarray) -> np.ndarray:
    """`vectors` (one, or one per row) scaled to length 1; a zero vector stays zero, which makes every similarity to it
    0."""
    norms = np.linalg.norm(vectors, axis=-1, keepdims=True)
    return np.divide(vectors, norms, out=np.zeros_like(vectors), where=norms > 0)


def _bits(unit: np.ndarray) -> bytes:
    """A vector's sign bits, padded to whole 64-bit words: two vectors' bits differ in few places when they are near."""
    packed = np.packbits(unit > 0)
    return np.pad(packed, (0, -len(packed) % 8)).tobytes()


def _coded(vector: Sequence[float]) -> tuple[bytes, bytes]:
    """A piece's stored form: its unit vector's sign bits and the unit vector as float16."""
    unit = _unit(np.asarray(vector, dtype=np.float32))
    return _bits(unit), unit.astype(np.float16).tobytes()


def _cut(body: str, start: int) -> int:
    """Where the piece of `body` from `start` ends: at a line break, else a space, in the second half of
    `_PIECE_CHARS`, else at `_PIECE_CHARS`."""
    end, half = start + _PIECE_CHARS, start + _PIECE_CHARS // 2
    at = body.rfind("\n", half, end)
    at = body.rfind(" ", half, end) if at < 0 else at
    return end if at < 0 else at + 1


def _pieces(fields: Mapping[str, str]) -> list[tuple[str, int, int]]:
    """The pieces a task is embedded as, `(field, start, stop)` each: every non-blank span of its body fields in order,
    up to `_PIECES_MAX`, or its title alone when they hold no text."""
    cut: list[tuple[str, int, int]] = []
    for field in _BODY:
        body, start = fields[field], 0
        while start < len(body) and len(cut) < _PIECES_MAX:
            stop = len(body) if len(body) - start <= _PIECE_CHARS else _cut(body, start)
            if body[start:stop].strip():
                cut.append((field, start, stop))
            start = stop
    return cut or [("title", 0, 0)]


def _piece_text(fields: Mapping[str, str], field: str, start: int, stop: int) -> str:
    return (fields["title"] if field == "title" else f"{fields['title']}\n{fields[field][start:stop]}")[:_TEXT_LIMIT]


def _around(text: str, query: str) -> str:
    """About `_SNIPPET_CHARS` of `text` around the first word starting with one of `query`'s, else its opening."""
    words = "|".join(map(re.escape, query.split()))
    at = match.start() if (match := re.search(rf"(?<!\w)(?:{words})", text, re.IGNORECASE)) else 0
    start, end = max(0, at - _SNIPPET_CHARS // 3), at + _SNIPPET_CHARS * 2 // 3
    start = text.find(" ", start) + 1 if start and " " in text[start:at] else start
    end = text.rfind(" ", at, end) if " " in text[at:end] else end
    return ("…" if start else "") + text[start:end].strip() + ("…" if end < len(text) else "")


def _snippet(text: str, query: str) -> str:
    return _around(text, query) if len(text) > 2 * _SNIPPET_CHARS else text


@dataclasses.dataclass(frozen=True)
class _Near:
    """The embedded pieces a query is ranked against, a row each: its task row (`rows`), its id (`ids`), its sign bits
    (a row of `matrix`, so one pass ranks them all) and whether it is still one of its task's pieces (`live`);
    `position` is each held task's rows.

    A refresh returns a new one, appending the pieces stored since past this one's rows of the shared `rows` and
    `buffer` and marking the rows they replace dead in its own `live`, so a search holding this one is unaffected: the
    rows it reads never change."""

    rows: np.ndarray
    ids: np.ndarray
    buffer: np.ndarray
    live: np.ndarray
    position: dict[int, list[int]]

    @classmethod
    def copied(cls, held: _Near | None, extra: int, words: int) -> _Near:
        """`held`'s live rows alone (none without one), in a new buffer with room for `extra` more and `_SPARE` of
        them all besides."""
        kept = np.flatnonzero(held.live) if held is not None else np.empty(0, dtype=np.int64)
        size = len(kept) + extra
        buffer = np.empty((size + int(size * _SPARE), words), dtype=np.uint64)
        rows = np.empty(len(buffer), dtype=np.int64)
        ids = np.empty(len(buffer), dtype=np.int64)
        if held is not None:
            np.take(held.buffer, kept, axis=0, out=buffer[: len(kept)])
            rows[: len(kept)] = held.rows[kept]
            ids[: len(kept)] = held.ids[kept]
        position: dict[int, list[int]] = {}
        for at, task in enumerate(rows[: len(kept)].tolist()):
            position.setdefault(task, []).append(at)
        return cls(rows, ids, buffer, np.ones(len(kept), dtype=bool), position)

    @property
    def matrix(self) -> np.ndarray:
        return self.buffer[: len(self.live)]

    def appended(self, rows: np.ndarray, ids: np.ndarray, bits: np.ndarray) -> _Near:
        """This with the pieces of `rows` (their `ids` and `bits`) appended, each task's set replacing the one held;
        only the newest `_Near`, which owns the spare rows, appends, and only when they hold `bits`."""
        size = len(self.live)
        self.buffer[size : size + len(rows)] = bits
        self.rows[size : size + len(rows)] = rows  # past any a refresh that failed before it was kept appended
        self.ids[size : size + len(rows)] = ids
        live = np.concatenate([self.live, np.ones(len(rows), dtype=bool)])
        fresh: dict[int, list[int]] = {}
        for at, task in enumerate(rows.tolist(), start=size):
            fresh.setdefault(task, []).append(at)
        position = dict(self.position)
        for task, ats in fresh.items():
            if (replaced := position.get(task)) is not None:
                live[replaced] = False
            position[task] = ats
        return dataclasses.replace(self, live=live, position=position)

    def without(self, gone: set[int]) -> _Near:
        """This with the tasks of `gone` (rowids) held no longer."""
        live, position = self.live.copy(), dict(self.position)
        for task in gone:
            live[position.pop(task)] = False
        return dataclasses.replace(self, live=live, position=position)

    def ranked(self, query: np.ndarray, first: int) -> Iterator[dict[int, list[int]]]:
        """The held tasks, nearest `query`'s bits first by their nearest piece, each with the ids of its `_READ`
        nearest pieces of those ranked so far, in batches: the tasks of the `first` nearest pieces, then of four times
        as many each batch, never one twice. Only the pieces a batch covers are sorted, so a search satisfied by the
        first batch never sorts the rest; each pass over every piece is one numpy call, as each lets a busy thread take
        the GIL."""
        distance = np.bitwise_count(self.matrix ^ query).sum(axis=1, dtype=np.uint16)
        seen, count = set[int](), first
        while len(distance):
            count = min(count, len(distance))
            nearest = np.argpartition(distance, count - 1)[:count] if count < len(distance) else np.arange(count)
            order = nearest[np.argsort(distance[nearest], kind="stable")]
            order = order[self.live[order]]
            batch: dict[int, list[int]] = {}
            for task, piece in zip(self.rows[order].tolist(), self.ids[order].tolist(), strict=True):
                if task not in seen and len(pieces := batch.setdefault(task, [])) < _READ:
                    pieces.append(piece)
            seen |= batch.keys()
            if batch:
                yield batch
            if count == len(distance):
                return
            count *= 4


class EmbeddingError(RuntimeError):
    """The embeddings or reranking service did not answer, or none is configured; the message names which."""


class SearchIndex:
    """Each placed task's text and the vectors of its pieces, searched by meaning."""

    def __init__(self, engine: Engine, settings: Search | None = None) -> None:
        self._engine = engine
        self._lock = threading.Lock()
        #: The embedded pieces' bits, read once, with the `_SHAPE` they were read at: the next search reads only the
        #: pieces stored since, whichever process wrote them.
        self._near: _Near | None = None
        self._shape: tuple[int, int] = (0, 0)
        #: The tasks whose stored bits are of another width than the held ones: the table counts them, the matrix not.
        self._unheld: set[int] = set()
        #: Held by the one search refreshing `_near`, which reads outside `_lock` so a write never waits for it.
        self._refreshing = threading.Lock()
        self._queries: OrderedDict[str, tuple[np.ndarray, np.ndarray]] = OrderedDict()
        #: Guards `_queries` alone, so a search never waits behind a write holding `_lock`.
        self._queries_lock = threading.Lock()
        self._url = settings.embeddings_url if settings else None
        self._model = settings.model if settings else None
        self._backfill = settings is None or settings.backfill
        self._recipe = f"{self._model} {_EMBEDDED_TEXT}"
        self._rerank = settings if settings and settings.rerank_url else None
        self._token = os.environ.get(settings.token_env) if settings and settings.token_env else None
        if settings and settings.token_env and not self._token:
            logger.warning("StarPulse: %s is not set, so embeddings requests carry no credentials", settings.token_env)

    @classmethod
    def open(cls, engine: Engine, settings: Search | None = None) -> SearchIndex:
        """The index in `engine`'s database, created when absent, and an index of an earlier shape carried over: a
        full-text table's rows are copied into the plain one, and vectors of whole tasks are dropped to be made again
        by piece. `settings` names the embeddings service, if any."""
        index = cls(engine, settings)
        with engine.begin() as connection:
            connection.exec_driver_sql("BEGIN IMMEDIATE")  # a second opener waits here, so one carries the index over
            connection.execute(text(_CREATE_FACETS))
            _plain(connection)
            connection.execute(text(_CREATE))
            connection.execute(text(_CREATE_TITLES))
            _pieced(connection)
            connection.execute(text(_CREATE_VECTORS))
            connection.execute(text(_CREATE_FIRSTS))
            connection.execute(text(_CREATE_VALUES))
            connection.execute(text(_CREATE_PENDING))
            if index._url:
                connection.execute(_DROP_OTHER_VALUES, {"model": index._recipe})
                connection.execute(_DROP_OTHER_RECIPES, {"model": index._recipe})
                if index._backfill:
                    connection.execute(_MARK_UNEMBEDDED, {"model": index._recipe})
        return index

    def index(self, task: BoardTask, finished_at: float | None = None) -> None:
        """Make the index hold `task` as it is now; a task already held unchanged is left alone.

        `finished_at` is when the task finished, which the feed knows for a task in the done lane; without it a settled
        task finished at its `settled_at` (0, older than any bound, when the board does not say) and any other is open."""
        if finished_at is None and task.settled:
            finished_at = task.settled_at or 0.0
        self.index_fields(
            task.id,
            title=task.title,
            description=task.description,
            criteria=task.acceptance_criteria,
            notes=task.notes,
            comments=task.comments,
            lane=task.settled or task.lane,
            labels=task.labels,
            finished_at=finished_at,
        )

    def index_fields(
        self,
        task_id: str,
        *,
        title: str,
        description: str,
        criteria: Sequence[str],
        notes: str,
        lane: str,
        labels: Sequence[str],
        finished_at: float | None = None,
        connection: Connection | None = None,
        comments: str = "",
    ) -> None:
        """Make the index hold these fields of `task_id` as they are now, as `index` does for a task. With `connection`
        the rows are written in its transaction, so a projector's rows and its index rows commit together."""
        facets = {"labels": "\n" + "".join(f"{label}\n" for label in labels), "finished_at": finished_at}
        fields = {
            "task": task_id,
            "title": title,
            "description": description,
            "criteria": "\n".join(criteria),
            "notes": notes,
            "comments": comments,
        }
        digest = hashlib.sha256("\x1f".join(fields.values()).encode()).hexdigest()
        row = _row(task_id)
        with self._lock:
            if connection is not None:
                self._write(connection, row, facets, fields, lane, digest)
            else:
                with self._engine.begin() as own:
                    self._write(own, row, facets, fields, lane, digest)

    def _write(self, connection: Connection, row: int, facets: dict, fields: dict, lane: str, digest: str) -> None:
        held = connection.execute(_HELD_FACETS, {"row": row}).one_or_none()
        if held is not None and held.finished_at is not None and facets["finished_at"] is not None:
            # a finished task keeps its earliest finish: a restart dates a done-lane entry the history lacks now
            facets["finished_at"] = min(held.finished_at, facets["finished_at"])
        if held is None or tuple(held) != tuple(facets.values()):
            connection.execute(_STORE_FACETS, {"row": row, **facets})
        stored = connection.execute(_HELD, {"row": row}).one_or_none()
        if stored is not None and stored.digest == digest:
            if stored.lane != lane:
                connection.execute(_RELANE, {"row": row, "lane": lane})
            return
        # the pieces stored for the old text stay searchable until `embed_pending` replaces them
        connection.execute(
            _UPSERT, {"row": row, "lane": lane, "digest": digest, "title_key": _title_key(fields["title"]), **fields}
        )
        connection.execute(_MARK_PENDING, {"row": row})

    def remove(self, task_id: str) -> None:
        """Drop `task_id` from the index; a task the index does not hold is a no-op."""
        row = {"row": _row(task_id)}
        with self._lock, self._engine.begin() as connection:
            for statement in (_DELETE, _DROP_VALUES, _DROP_VECTORS, _CLEAR_PENDING, _DROP_FACETS):
                connection.execute(statement, row)

    def search(
        self,
        query: str,
        limit: int = 10,
        *,
        labels: Sequence[str] = (),
        finished_since: float | None = None,
        before: tuple[str, int] | None = None,
        located: bool = True,
    ) -> list[dict]:
        """The tasks nearest `query` in meaning, best first, as `{task, title, lane, score, field, snippet}`: `score` is
        the cosine similarity of the query's vector and the task's nearest piece's, at least `_RECALL_FLOOR`, and
        `field` and `snippet` name that piece. Without `located` a hit carries no `field` or `snippet`.

        A hit carries every one of `labels`, and with `finished_since` (epoch seconds) a task that finished before it
        is no hit; an open task always may be. With `before` (a task key's prefix and number) a hit is a task of its
        prefix with a lower number, created before it; every filter applies before `limit` cuts.

        Raises `EmbeddingError` when no embeddings service is configured or the query cannot be embedded. Under a
        request's trace the query's vector is an `embed` span, catching the held bits up with the stored pieces
        `vectors`, ranking and filtering the tasks by them and reading their nearest pieces `near`, and scoring and
        reading the hits `read`."""
        query = " ".join(query.split())
        if not query:
            return []
        limit = max(1, limit)
        tracer = trace.get_tracer("starpulse")
        with tracer.start_as_current_span("embed"):
            unit, bits = self._query_vector(query)
        with tracer.start_as_current_span("vectors"):
            near = self._near_vectors(bits.nbytes)
        filtered, narrowing = _filtered(labels, finished_since, before)
        with self._engine.connect() as connection:
            with tracer.start_as_current_span("near"):
                wanted = limit + _POOL
                ranked = near.ranked(bits, wanted * _FIRST_PIECES)
                kept, pieces, vectors = self._kept(connection, ranked, wanted, unit.size * 2, filtered, narrowing)
            with tracer.start_as_current_span("read"):
                return self._scored(connection, kept, pieces, vectors, unit, query, limit, located)

    @staticmethod
    def _kept(
        connection: Connection,
        ranked: Iterator[dict[int, list[int]]],
        wanted: int,
        width: int,
        filtered: str,
        narrowing: dict,
    ) -> tuple[list[int], list[list], bytes]:
        """The first `wanted` `ranked` tasks still indexed that pass `filtered`, checked a batch at a time (most pass,
        so the first batch usually suffices), and their nearest pieces read with them: `[task, field, start, stop]` a
        piece and their full vectors, `width` bytes each, end to end."""
        kept: list[int] = []
        pieces: list[list] = []
        vectors = b""
        for batch in ranked:
            passed, listing, blob = connection.exec_driver_sql(
                _NEAR_KEPT.format(filtered=filtered),
                {
                    "candidates": json.dumps(list(batch.items())),
                    "limit": wanted - len(kept),
                    "width": width,
                    **narrowing,
                },
            ).one()
            kept += json.loads(passed)
            pieces += json.loads(listing)
            vectors += blob or b""
            if len(kept) == wanted:
                break
        return kept, pieces, vectors

    def _scored(
        self,
        connection: Connection,
        kept: list[int],
        pieces: list[list],
        vectors: bytes,
        unit: np.ndarray,
        query: str,
        limit: int,
        located: bool,
    ) -> list[dict]:
        """The `limit` best of `kept` by the full `vectors` of their `pieces`, each scored by its nearest one, in the
        order `search` returns."""
        if not pieces:
            return []
        values = np.frombuffer(vectors, dtype=np.float16).reshape(-1, unit.size).astype(np.float32)
        # einsum, not `@`: a product through BLAS fans out over every core, which on a busy host costs more than it saves
        similarities = np.einsum("ij,j->i", values, unit).tolist()
        best: dict[int, tuple[float, str, int, int]] = {}
        for (task, field, start, stop), similarity in zip(pieces, similarities, strict=True):
            if task not in best or similarity > best[task][0]:
                best[task] = (similarity, field, start, stop)
        rank = {task: at for at, task in enumerate(kept)}
        hits = sorted((task for task in best if best[task][0] >= _RECALL_FLOOR), key=lambda t: (-best[t][0], rank[t]))
        hits = hits[:limit]
        if not hits:
            return []
        found = json.loads(
            connection.exec_driver_sql(
                _HITS, {"hits": json.dumps([[task, *best[task][1:]] for task in hits])}
            ).scalar_one()
        )
        return [
            {"task": hit["task"], "title": hit["title"], "lane": hit["lane"], "score": best[task][0]}
            | ({"field": best[task][1], "snippet": _snippet(hit["snippet"] or hit["title"], query)} if located else {})
            for task, hit in zip(hits, found, strict=True)
        ]

    def titled(self, title: str) -> list[dict]:
        """Every task whose title is `title`, ignoring case and spacing, as `{task, title, lane}` by task id."""
        with self._engine.connect() as connection:
            return json.loads(connection.exec_driver_sql(_TITLED, {"key": _title_key(title)}).scalar_one())

    def matches(self, query: str, tasks: Sequence[str]) -> dict[str, list[dict]]:
        """For each of `tasks` holding a word starting with one of `query`'s, every field holding one, in `_FIELDS`
        order, as `{field, snippet}`: the text around the words, cut as a hit's is. A task holding none, or not
        indexed, is absent."""
        words = query.split()
        if not words or not tasks:
            return {}
        pattern = re.compile("|".join(rf"(?<!\w){re.escape(word)}" for word in words), re.IGNORECASE)
        with self._engine.connect() as connection:
            found = connection.exec_driver_sql(
                _MATCHED, {"rows": json.dumps([_row(task) for task in tasks])}
            ).scalar_one()
        held = {
            row["task"]: [
                {"field": field, "snippet": _snippet(row[field], query)}
                for field in _FIELDS
                if pattern.search(row[field])
            ]
            for row in json.loads(found)
        }
        return {task: fields for task, fields in held.items() if fields}

    def warm(self) -> None:
        """Read the stored pieces' bits now, so the first search of a new process does not pay for it; a no-op with
        none."""
        with self._engine.connect() as connection:
            width = connection.exec_driver_sql(_WIDTH, {"model": self._recipe}).scalar()
        if width:
            self._near_vectors(width)

    def _near_vectors(self, width: int) -> _Near:
        """Every embedded piece whose bits are `width` bytes, read again only for the pieces any process has stored or
        dropped since the last read (all of them the first time). The shape is read before the pieces, so a write
        between the two is read again next time, never missed."""
        with self._refreshing:
            held = self._near
            if held is not None and held.buffer.shape[1] * 8 != width:
                held = None
            with self._engine.connect() as connection:
                shape = tuple(connection.exec_driver_sql(_SHAPE, {"model": self._recipe}).one())
                if held is not None and shape == self._shape:
                    return held
            near, odd = self._read_near(held, 0 if held is None else self._shape[1], width)
            unheld = odd | (set() if held is None else self._unheld - near.position.keys())
            if len(near.position) + len(unheld) > shape[0]:  # a task's pieces were dropped since
                with self._engine.connect() as connection:
                    kept = set(
                        json.loads(connection.exec_driver_sql(_EMBEDDED_TASKS, {"model": self._recipe}).scalar_one())
                    )
                near, unheld = near.without(near.position.keys() - kept), unheld & kept
            self._near, self._shape, self._unheld = near, shape, unheld
            return near

    def _read_near(self, held: _Near | None, newest: int, width: int) -> tuple[_Near, set[int]]:
        """`held` with the pieces stored after id `newest` appended, or every piece when nothing is held, and the tasks
        read whose bits are of another width, which it holds no longer."""
        bounds = {"model": self._recipe, "newest": newest, "width": width}
        with self._engine.connect() as connection:
            tasks, ids, blob = connection.exec_driver_sql(_EMBEDDED_SINCE, bounds).one()
            odd = set(json.loads(connection.exec_driver_sql(_ODD_SINCE, bounds).scalar_one()))
        rows = np.array(json.loads(tasks), dtype=np.int64)
        bits = np.frombuffer(blob or b"", dtype=np.uint64).reshape(-1, width // 8)
        if held is None or len(held.live) + len(rows) > len(held.buffer):
            held = _Near.copied(held, len(rows), width // 8)
        near = held.appended(rows, np.array(json.loads(ids), dtype=np.int64), bits)
        return near.without(odd & near.position.keys()), odd

    def drop_pending(self) -> None:
        """Leave every task now awaiting vectors without them until it changes again."""
        with self._lock, self._engine.begin() as connection:
            connection.exec_driver_sql(f"DELETE FROM {_PENDING_TABLE}")

    def embed_pending(self) -> int:
        """Embed the pieces of every task changed since its pieces were stored, reusing a piece whose text is
        unchanged, and return how many tasks were stored; 0 with no embeddings service configured. A service that
        fails raises `EmbeddingError` and leaves the rest pending."""
        stored = 0
        while self._url:
            with self._engine.connect() as connection:
                task = connection.execute(_PENDING).one_or_none()
                if task is None:
                    break
                held = {
                    digest: (bytes.fromhex(bits), bytes.fromhex(vector))
                    for digest, bits, vector in json.loads(
                        connection.execute(_HELD_PIECES, {"row": task.row, "model": self._recipe}).scalar_one()
                    )
                }
            fields = task._mapping
            pieces = []
            for at, (field, start, stop) in enumerate(_pieces(fields)):
                embedded = _piece_text(fields, field, start, stop)
                digest = hashlib.blake2b(embedded.encode(), digest_size=16).hexdigest()
                if digest not in held:  # one text a request: a query waits behind one at most
                    held[digest] = _coded(self._embed([embedded])[0])
                bits, vector = held[digest]
                pieces.append(
                    {
                        "piece": at,
                        "field": field,
                        "start": start,
                        "stop": stop,
                        "hash": digest,
                        "bits": bits,
                        "vector": vector,
                    }
                )
            keys = {"row": task.row, "model": self._recipe}
            with self._engine.begin() as connection:
                if not connection.execute(_CLAIM, {**keys, "digest": task.digest}).rowcount:
                    continue  # replaced or removed since it was read: the next read takes it as it is now
                connection.execute(_DROP_VALUES, keys)
                connection.execute(_DROP_VECTORS, keys)
                connection.execute(_STORE_PIECE, [{**keys, **piece} for piece in pieces])
                connection.execute(_STORE_VALUE, [{**keys, **piece} for piece in pieces])
            stored += 1
        return stored

    def keep_embedding(self, stop: StopEvent, log: "EventLog") -> None:
        """Run `embed_pending` now and each time the pending set moves (a task change marks its index row) until
        `stop` is set; a failed pass is logged and retried after `_RETRY` seconds."""

        def catch_up() -> None:
            while not stop.is_set():
                try:
                    self.embed_pending()
                    return
                except (EmbeddingError, SQLAlchemyError) as exc:
                    logger.warning("StarPulse: cannot embed tasks for search: %s", exc)
                    # adr-exempt: retry
                    stop.wait(_RETRY)

        log.run_on_wake(stop, catch_up, "StarPulse: the search embedding pass failed", _PENDING_SIGNAL)

    def _query_vector(self, query: str) -> tuple[np.ndarray, np.ndarray]:
        """`query`'s unit vector and its bits as 64-bit words, held from an earlier search or embedded now (up to
        `_QUERY_ATTEMPTS` times `_QUERY_TIMEOUT` seconds) and kept for the next."""
        if not self._url:
            raise EmbeddingError(
                "this server names no embeddings service ([search] embeddings_url), so it cannot search by meaning"
            )
        with self._queries_lock:
            if (held := self._queries.get(query)) is not None:
                self._queries.move_to_end(query)
                return held
        for attempt in range(1, _QUERY_ATTEMPTS + 1):
            try:
                vector = self._embed([query[:_TEXT_LIMIT]], _QUERY_TIMEOUT)[0]
                break
            except EmbeddingError as exc:
                logger.warning("StarPulse: cannot embed the search query (attempt %d): %s", attempt, exc)
                if attempt == _QUERY_ATTEMPTS:
                    raise
        unit = _unit(np.asarray(vector, dtype=np.float32))
        coded = (unit, np.frombuffer(_bits(unit), dtype=np.uint64))
        with self._queries_lock:
            self._queries[query] = coded
            while len(self._queries) > _QUERY_VECTORS:
                self._queries.popitem(last=False)
        return coded

    def rerank(self, query: str, documents: list[str]) -> list[float] | None:
        """How well each of `documents` answers `query`, by the configured reranker (`POST {model, query, documents}`,
        `results[].relevance_score` by `index`); None when none is configured."""
        if self._rerank is None:
            return None
        settings = self._rerank
        body = {
            "model": settings.rerank_model,
            "query": settings.rerank_query.replace("{query}", query),
            "documents": [settings.rerank_document.replace("{document}", document) for document in documents],
        }
        try:
            with urllib.request.urlopen(self._request(settings.rerank_url, body), timeout=_RERANK_TIMEOUT) as response:
                scored = {item["index"]: float(item["relevance_score"]) for item in json.load(response)["results"]}
            return [scored[index] for index in range(len(documents))]
        except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError) as exc:
            raise EmbeddingError(f"the reranking service at {settings.rerank_url} failed: {exc}") from exc

    @staticmethod
    def _request(url: str, body: dict[str, object], token: str | None = None) -> urllib.request.Request:
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return urllib.request.Request(url, json.dumps(body).encode(), headers, method="POST")

    def _embed(self, texts: list[str], timeout: float = _TIMEOUT) -> list[list[float]]:
        """One vector per text from the service (OpenAI-compatible: `POST {model, input}`, `data[].embedding`)."""
        request = self._request(self._url, {"model": self._model, "input": texts}, self._token)
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                data = sorted(json.load(response)["data"], key=lambda item: item["index"])
            vectors = [item["embedding"] for item in data]
        except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError) as exc:
            raise EmbeddingError(f"the embeddings service at {self._url} failed: {exc}") from exc
        numbers = all(isinstance(v, list) and v and all(isinstance(x, int | float) for x in v) for v in vectors)
        if len(vectors) != len(texts) or not numbers:
            raise EmbeddingError(
                f"the embeddings service at {self._url} did not answer with one vector of numbers per text"
            )
        return vectors


def _plain(connection: Connection) -> None:
    """Copies a full-text (FTS5) index into the plain table, keeping every task's row and so its facets."""
    made = connection.exec_driver_sql(f"SELECT sql FROM sqlite_master WHERE name = '{_TABLE}'").scalar()
    if made is None or "VIRTUAL" not in made.upper():
        return
    connection.exec_driver_sql(f"ALTER TABLE {_TABLE} RENAME TO {_TABLE}_words")
    connection.exec_driver_sql(_CREATE)
    connection.connection.driver_connection.create_function("title_key", 1, _title_key, deterministic=True)
    connection.exec_driver_sql(
        f"INSERT INTO {_TABLE} SELECT rowid, task, title, description, criteria, notes, comments, lane, digest, "
        f"title_key(title) FROM {_TABLE}_words"
    )
    connection.exec_driver_sql(f"DROP TABLE {_TABLE}_words")


def _pieced(connection: Connection) -> None:
    """Drops a vectors table of whole tasks, which `_MARK_UNEMBEDDED` then queues to be made again by piece."""
    made = connection.exec_driver_sql(f"SELECT sql FROM sqlite_master WHERE name = '{_VECTORS}'").scalar()
    if made is not None and "bits" not in made:
        connection.exec_driver_sql(f"DROP TABLE {_VECTORS}")
