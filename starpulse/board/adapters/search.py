"""Search of the board's tasks by meaning, kept in the instance's own database.

The index holds each placed task's id, title, description, acceptance criteria, notes and comments in a plain table
beside the event log. A row has a UUID `id` and names its task by a unique `task_id`, so replacing a task and reading its
stored digest are point lookups, and a task placed again unchanged, as every task is on a restart, writes nothing.

Each task's text is cut into pieces of about `_PIECE_CHARS` (its title alone when it has no other text), and the
embeddings service (`[search] embeddings_url`) makes a vector of each piece prefixed by the title, so words found only
in a note or a comment still find the task. A search embeds the query, ranks every held piece by the bits of its vector
(one sign bit a number), and scores every piece of the nearest tasks again by their full vectors, a task by its best
piece. Both are held in memory, about 4 KB a piece at 1,024 dimensions. Embedding never runs on the feed's path: `index` writes the text row and `embed_pending` (run by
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
import time
import urllib.error
import urllib.request
import uuid
from collections import OrderedDict
from collections.abc import Iterator, Mapping, Sequence
from itertools import chain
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

_TABLE = "task_search"
#: A row per task: `task_id` is the task's UUID, `key` its key (`PROJ-45`) a result names it by, and `title_key` the title
#: casefolded with its spaces collapsed, which a create's duplicate search looks a title up by.
_CREATE = (
    f"CREATE TABLE IF NOT EXISTS {_TABLE} (id TEXT PRIMARY KEY, task_id TEXT NOT NULL UNIQUE, key TEXT NOT NULL, "
    "title TEXT NOT NULL, description TEXT NOT NULL, criteria TEXT NOT NULL, notes TEXT NOT NULL, "
    "comments TEXT NOT NULL, lane TEXT NOT NULL, digest TEXT NOT NULL, title_key TEXT NOT NULL)"
)
_CREATE_TITLES = f"CREATE INDEX IF NOT EXISTS {_TABLE}_titles ON {_TABLE} (title_key)"
_CREATE_KEYS = f"CREATE INDEX IF NOT EXISTS {_TABLE}_keys ON {_TABLE} (key)"
#: The text fields in the order `matches` names them; a result's `task` is the row's `key`.
_FIELDS = ("task", "title", "description", "criteria", "notes", "comments")
_COLUMNS = ", ".join(f"{_TABLE}.key AS task" if field == "task" else field for field in _FIELDS)
#: The fields cut into pieces, each prefixed by the title when embedded.
_BODY = ("description", "criteria", "notes", "comments")
_SNIPPET_CHARS = 160


def _one_row(select: str, *columns: str) -> str:
    """`select`'s rows, in its order, as one JSON array in one row. `sqlite3` gives up the GIL at every step, and a thread
    asking for it back waits behind the API worker's other runnable threads, up to the interpreter's switch interval
    (0.5 ms there) for each: a search stepping through fifty rows one at a time cost 100 to 200 ms live for 25 ms of work."""
    members = ", ".join(f"'{column}', {column}" for column in columns)
    return f"SELECT json_group_array(json_object({members})) FROM ({select})"


def _upsert(table: str, key: str, *columns: str) -> str:
    """An insert of `columns` that, on a row already held for `key`, replaces the others and keeps its `id`."""
    names = ", ".join(("id", key, *columns))
    values = ", ".join(f":{name}" for name in ("id", key, *columns))
    replaced = ", ".join(f"{column} = excluded.{column}" for column in columns)
    return f"INSERT INTO {table} ({names}) VALUES ({values}) ON CONFLICT ({key}) DO UPDATE SET {replaced}"


_HELD = text(f"SELECT digest, lane FROM {_TABLE} WHERE task_id = :task_id")
_RELANE = text(f"UPDATE {_TABLE} SET lane = :lane WHERE task_id = :task_id")
_UPSERT = text(
    _upsert(
        _TABLE, "task_id", "key", "title", "description", "criteria", "notes", "comments", "lane", "digest", "title_key"
    )
)
_DELETE = text(f"DELETE FROM {_TABLE} WHERE task_id = :task_id")
_TITLED = _one_row(
    f"SELECT key AS task, title, lane FROM {_TABLE} WHERE title_key = :title_key ORDER BY key", "task", "title", "lane"
)
_MATCHED = _one_row(
    f"SELECT {_COLUMNS} FROM {_TABLE} WHERE {_TABLE}.key IN (SELECT value FROM json_each(:keys))", *_FIELDS
)
#: A row per piece: its task, which field and character span of it the piece is, the hash of the text embedded (so an
#: unchanged piece keeps its vector when its task changes) and its vector's sign bits. `seq` only grows, so a piece
#: stored again never takes an old piece's `seq`, even after the newest was dropped (`_STORE_PIECE` takes the later of the
#: clock and one past the newest): a search tells what changed from the newest `seq` alone. The full vector, as
#: float16, is the row of `_VALUES` for the piece, which its removal takes with it.
_VECTORS = "task_vectors"
_CREATE_VECTORS = (
    f"CREATE TABLE IF NOT EXISTS {_VECTORS} (id TEXT PRIMARY KEY, seq INTEGER NOT NULL UNIQUE, task_id TEXT NOT NULL, "
    "model TEXT NOT NULL, piece INTEGER NOT NULL, field TEXT NOT NULL, start INTEGER NOT NULL, stop INTEGER NOT NULL, "
    "hash TEXT NOT NULL, bits BLOB NOT NULL, UNIQUE (task_id, model, piece))"
)
#: Each embedded task's first piece, which counts the embedded tasks without walking their pieces.
_CREATE_FIRSTS = f"CREATE INDEX IF NOT EXISTS {_VECTORS}_firsts ON {_VECTORS} (model, task_id) WHERE piece = 0"
_VALUES = "task_vector_values"
_CREATE_VALUES = (
    f"CREATE TABLE IF NOT EXISTS {_VALUES} (id TEXT PRIMARY KEY, "
    f"task_vector_id TEXT NOT NULL UNIQUE REFERENCES {_VECTORS} (id) ON DELETE CASCADE, vector BLOB NOT NULL)"
)
_DROP_VECTORS = text(f"DELETE FROM {_VECTORS} WHERE task_id = :task_id")
_DROP_OTHER_RECIPES = text(f"DELETE FROM {_VECTORS} WHERE model != :model")
#: What a search may filter a task by, a row per task: its labels, each on its own line so a label matches whole, and
#: when it finished (settled, or entered the done lane), NULL while it is open.
_FACETS = "task_facets"
_CREATE_FACETS = (
    f"CREATE TABLE IF NOT EXISTS {_FACETS} (id TEXT PRIMARY KEY, task_id TEXT NOT NULL UNIQUE, labels TEXT NOT NULL, "
    "finished_at REAL)"
)
_HELD_FACETS = text(f"SELECT labels, finished_at FROM {_FACETS} WHERE task_id = :task_id")
_STORE_FACETS = text(_upsert(_FACETS, "task_id", "labels", "finished_at"))
_DROP_FACETS = text(f"DELETE FROM {_FACETS} WHERE task_id = :task_id")
#: How a task is embedded, which keys its vectors with the model: changing it makes every vector again.
_EMBEDDED_TEXT = "title+pieces"
#: Characters of a task's text one piece holds at most (mxbai-embed-large reads 512 tokens), and the pieces a task is
#: cut into at most: the comments of the longest threads past that are not embedded.
_PIECE_CHARS = 2000
_PIECES_MAX = 64
#: The pieces stored after `seq` `newest` whose bits are `:width` bytes and full vectors `:bytes`, as one row: their
#: tasks, their `seq`s, ascending, and their bits end to end. As `seq`s only grow, these are every piece stored since the
#: held ones were read (all of them from `newest` 0).
_EMBEDDED_SINCE = (
    "SELECT json_group_array(task_id), json_group_array(seq), unhex(group_concat(hex(bits), '')) FROM (SELECT "
    f"piece.task_id, piece.seq, piece.bits FROM {_VECTORS} AS piece CROSS JOIN {_VALUES} AS value "
    "ON value.task_vector_id = piece.id WHERE piece.model = :model AND piece.seq > :newest "
    "AND length(piece.bits) = :width AND length(value.vector) = :bytes ORDER BY piece.seq)"
)
#: The tasks stored after `seq` `newest` whose bits or vectors are of another size, which no search of this size holds.
_ODD_SINCE = (
    f"SELECT json_group_array(DISTINCT piece.task_id) FROM {_VECTORS} AS piece "
    f"LEFT JOIN {_VALUES} AS value ON value.task_vector_id = piece.id "
    "WHERE piece.model = :model AND piece.seq > :newest "
    "AND (length(piece.bits) != :width OR length(value.vector) IS NOT :bytes)"
)
#: Pieces whose full vectors one statement reads, so a first read of them all never builds one string of every vector.
_BATCH = 4096
#: The full vectors of `:bytes` bytes of the pieces whose `seq`s are `:seqs`, as one row: their `seq`s and the vectors
#: end to end.
_VALUES_OF = (
    "SELECT json_group_array(seq), unhex(group_concat(hex(vector), '')) FROM (SELECT piece.seq, value.vector "
    f"FROM {_VECTORS} AS piece JOIN {_VALUES} AS value ON value.task_vector_id = piece.id "
    "WHERE piece.seq IN (SELECT value FROM json_each(:seqs)) AND length(value.vector) = :bytes ORDER BY piece.seq)"
)
#: Of the tasks given nearest first, those still indexed that pass a search's `_filtered` clause, cut to `:limit`, as one
#: row: their ids in that order.
_NEAR_KEPT = (
    f"SELECT json_group_array(task_id) FROM (SELECT {_TABLE}.task_id AS task_id FROM json_each(:candidates) AS near "
    f"JOIN {_TABLE} ON {_TABLE}.task_id = near.value WHERE 1{{filtered}} ORDER BY near.key LIMIT :limit)"
)
_SPAN = "substr({field}, piece.start + 1, piece.stop - piece.start)"
#: The hits, given as `[task id, piece seq]` best first, with the field and text of the piece each was found by; its
#: title when that piece was replaced since it was scored.
_HITS = _one_row(
    f"SELECT {_TABLE}.key AS task, title, lane, ifnull(piece.field, 'title') AS field, CASE piece.field "
    + " ".join(f"WHEN '{field}' THEN {_SPAN.format(field=field)}" for field in _BODY)
    + f" ELSE title END AS snippet FROM json_each(:hits) AS near JOIN {_TABLE} ON {_TABLE}.task_id = near.value ->> 0 "
    f"LEFT JOIN {_VECTORS} AS piece ON piece.seq = near.value ->> 1 ORDER BY near.key",
    "task",
    "title",
    "lane",
    "field",
    "snippet",
)
#: The tasks that may lack vectors, a row each: a changed task adds itself, storing its pieces removes it, and `open`
#: adds the tasks lacking any, so a pass with nothing to embed reads one empty table, never every task.
_PENDING_TABLE = "task_pending"
#: The pending set's size and its newest row's id (a time-ordered UUID): it moves when a task is marked pending or
#: embedded, so `keep_embedding` wakes for those only.
_PENDING_SIGNAL = f"SELECT count(*), coalesce(max(id), '') FROM {_PENDING_TABLE}"
_CREATE_PENDING = f"CREATE TABLE IF NOT EXISTS {_PENDING_TABLE} (id TEXT PRIMARY KEY, task_id TEXT NOT NULL UNIQUE)"
_MARK_PENDING = text(f"INSERT OR IGNORE INTO {_PENDING_TABLE} (id, task_id) VALUES (:id, :task_id)")
_CLEAR_PENDING = text(f"DELETE FROM {_PENDING_TABLE} WHERE task_id = :task_id")
_UNEMBEDDED = text(
    f"SELECT task_id FROM {_TABLE} WHERE task_id NOT IN (SELECT task_id FROM {_PENDING_TABLE}) "
    f"AND task_id NOT IN (SELECT task_id FROM {_VECTORS} WHERE model = :model AND piece = 0)"
)
_PENDING = text(
    f"SELECT {_TABLE}.task_id AS task_id, title, {', '.join(_BODY)}, digest FROM {_PENDING_TABLE} "
    f"CROSS JOIN {_TABLE} ON {_TABLE}.task_id = {_PENDING_TABLE}.task_id "
    f"WHERE {_TABLE}.task_id NOT IN (SELECT value FROM json_each(:refused)) LIMIT 1"
)
#: The pieces a task holds now, keyed by the hash of their text, so a piece its change left alone is not embedded again.
_HELD_PIECES = text(
    f"SELECT json_group_array(json_array(piece.hash, hex(piece.bits), hex(value.vector))) FROM {_VECTORS} AS piece "
    f"JOIN {_VALUES} AS value ON value.task_vector_id = piece.id "
    "WHERE piece.task_id = :task_id AND piece.model = :model"
)
#: Takes the task off the pending set only while its text is still what was embedded: its first write, so the check and
#: the pieces stored after it are one step against a writer, and a task replaced since stays pending for the next read.
_CLAIM = text(
    f"DELETE FROM {_PENDING_TABLE} WHERE task_id = :task_id "
    f"AND (SELECT digest FROM {_TABLE} WHERE task_id = :task_id) = :digest"
)
#: `:now` (microseconds) or one past the newest `seq`, whichever is later.
_STORE_PIECE = text(
    f"INSERT INTO {_VECTORS} (id, seq, task_id, model, piece, field, start, stop, hash, bits) "
    f"VALUES (:id, max((SELECT coalesce(max(seq), 0) + 1 FROM {_VECTORS}), :now), :task_id, :model, :piece, :field, "
    ":start, :stop, :hash, :bits)"
)
_STORE_VALUE = text(f"INSERT INTO {_VALUES} (id, task_vector_id, vector) VALUES (:value_id, :id, :vector)")
#: The least cosine similarity at which a task is still a hit: under mxbai-embed-large a reworded task's original scores
#: about 0.6 and an unrelated task 0.53 at most.
_RECALL_FLOOR = 0.55
#: Tasks past `limit` a search scores by their full vectors, so a task the bits rank low can still rise into the cut.
_POOL = 50
#: Pieces the first batch of `_Near.ranked` covers per task a search wants; each further batch covers four times as
#: many. Three cover about twice the tasks wanted (2,000-character pieces, 21,000 tasks), and the filter's cost grows
#: faster than its batch: 300 tasks 0.7 ms, 800 tasks 3 ms.
_FIRST_PIECES = 3
#: Spare rows a read of every piece leaves in the held buffer, as a share of the rows it holds: each piece stored since
#: is appended into them, and only once they run out are the live rows copied to a new buffer.
_SPARE = 0.25
#: The recipe's embedded task count and the table's newest `seq`. Other processes write it (`starpulse worker search`
#: stores pieces, the board worker's fold drops them), and as `seq`s only grow, no write leaves both unchanged: an
#: unchanged pair keeps the held pieces without reading one, and a count the held and unheld tasks exceed is a drop.
_SHAPE = (
    f"SELECT (SELECT count(*) FROM {_VECTORS} WHERE model = :model AND piece = 0), "
    f"(SELECT coalesce(max(seq), 0) FROM {_VECTORS})"
)
#: Every task the recipe holds pieces for, one JSON row, read when a task's pieces were dropped.
_EMBEDDED_TASKS = f"SELECT json_group_array(task_id) FROM {_VECTORS} WHERE model = :model AND piece = 0"
#: The numbers in one stored piece's vector, which `warm` reads before it knows what a search would ask for.
_SIZE = (
    f"SELECT length(value.vector) / 2 FROM {_VECTORS} AS piece JOIN {_VALUES} AS value "
    "ON value.task_vector_id = piece.id WHERE piece.model = :model LIMIT 1"
)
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
_REFUSING = frozenset({400, 413, 422})  # statuses that refuse the text itself: sending it again cannot succeed


def _filtered(
    labels: Sequence[str],
    finished_since: float | None,
    before: tuple[str, int] | None = None,
    *,
    task_id: str = f"{_TABLE}.task_id",
) -> tuple[str, dict]:
    """The condition, ANDed onto a query's WHERE, that keeps the tasks carrying every one of `labels`, not finished
    before `finished_since` (epoch seconds) and, with `before` (a key's prefix and number), of that prefix and a lower
    number, with its parameters; no condition when none narrows. `task_id` is the outer column compared to the facets'
    `task_id`, in a select over the search table, whose `key` `before` reads."""
    conditions = [f"instr(labels, :label_{at}) > 0" for at in range(len(labels))]
    parameters: dict = {f"label_{at}": f"\n{label}\n" for at, label in enumerate(labels)}
    if finished_since is not None:
        conditions.append("(finished_at IS NULL OR finished_at >= :finished_since)")
        parameters["finished_since"] = finished_since
    clause = (
        f" AND EXISTS (SELECT 1 FROM {_FACETS} WHERE {_FACETS}.task_id = {task_id} AND {' AND '.join(conditions)})"
        if conditions
        else ""
    )
    if before is not None:
        key = f"{_TABLE}.key"
        clause += (
            f" AND substr({key}, 1, length(:before_prefix)) = :before_prefix"
            f" AND substr({key}, length(:before_prefix) + 1) GLOB '[0-9]*'"
            f" AND substr({key}, length(:before_prefix) + 1) NOT GLOB '*[^0-9]*'"
            f" AND CAST(substr({key}, length(:before_prefix) + 1) AS INTEGER) < :before_number"
        )
        parameters |= {"before_prefix": f"{before[0]}-", "before_number": before[1]}
    return clause, parameters


def _new_id() -> str:
    """A new row's primary key: a UUIDv7, so ids sort by the time they were made."""
    return str(uuid.uuid7())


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
    """The embedded pieces a query is ranked against, a row each: its task's id (`tasks`), its `seq` (`seqs`), its sign bits
    (a row of `matrix`, so one pass ranks them all), its full vector (`values`) and whether it is still one of its
    task's pieces (`live`); `position` is each held task's rows.

    `buffer` is column-major: `ranked` then reads each word of every piece as one run of memory.

    A refresh returns a new one, appending the pieces stored since past this one's rows of the shared `rows`, `values`
    and `buffer` and marking the rows they replace dead in its own `live`, so a search holding this one is unaffected: the
    rows it reads never change."""

    tasks: np.ndarray
    seqs: np.ndarray
    buffer: np.ndarray
    values: np.ndarray
    live: np.ndarray
    position: dict[str, list[int]]

    @classmethod
    def copied(cls, held: _Near | None, extra: int, size: int) -> _Near:
        """`held`'s live rows alone (none without one), in a new buffer with room for `extra` more and `_SPARE` of
        them all besides; `size` is the numbers in a vector."""
        kept = np.flatnonzero(held.live) if held is not None else np.empty(0, dtype=np.int64)
        count = len(kept) + extra
        buffer = np.empty((count + int(count * _SPARE), (size + 63) // 64), dtype=np.uint64, order="F")
        values = np.empty((len(buffer), size), dtype=np.float32)
        tasks = np.empty(len(buffer), dtype=object)
        seqs = np.empty(len(buffer), dtype=np.int64)
        if held is not None:
            buffer[: len(kept)] = held.buffer[kept]  # `np.take` would first copy all of a column-major `buffer`
            np.take(held.values, kept, axis=0, out=values[: len(kept)])
            tasks[: len(kept)] = held.tasks[kept]
            seqs[: len(kept)] = held.seqs[kept]
        position: dict[str, list[int]] = {}
        for at, task in enumerate(tasks[: len(kept)].tolist()):
            position.setdefault(task, []).append(at)
        return cls(tasks, seqs, buffer, values, np.ones(len(kept), dtype=bool), position)

    @property
    def matrix(self) -> np.ndarray:
        return self.buffer[: len(self.live)]

    def appended(self, tasks: np.ndarray, seqs: np.ndarray, bits: np.ndarray) -> _Near:
        """This with the pieces of `tasks` (their `seqs` and `bits`) appended, each task's set replacing the one held;
        only the newest `_Near`, which owns the spare rows, appends, and only when they hold `bits`."""
        size = len(self.live)
        self.buffer[size : size + len(tasks)] = bits
        self.tasks[size : size + len(tasks)] = tasks  # past any a refresh that failed before it was kept appended
        self.seqs[size : size + len(tasks)] = seqs
        live = np.concatenate([self.live, np.ones(len(tasks), dtype=bool)])
        fresh: dict[str, list[int]] = {}
        for at, task in enumerate(tasks.tolist(), start=size):
            fresh.setdefault(task, []).append(at)
        position = dict(self.position)
        for task, ats in fresh.items():
            if (replaced := position.get(task)) is not None:
                live[replaced] = False
            position[task] = ats
        return dataclasses.replace(self, live=live, position=position)

    def without(self, gone: set[str]) -> _Near:
        """This with the tasks of `gone` (task ids) held no longer."""
        live, position = self.live.copy(), dict(self.position)
        for task in gone:
            live[position.pop(task)] = False
        return dataclasses.replace(self, live=live, position=position)

    def ranked(self, query: np.ndarray, first: int) -> Iterator[list[str]]:
        """The held tasks, nearest `query`'s bits first by their nearest piece, in batches: the tasks of the `first`
        nearest pieces, then of four times as many each batch, never one twice. Only the pieces a batch covers are
        sorted, so a search satisfied by the first batch never sorts the rest; each pass over every piece is one numpy
        call, as each lets a busy thread take the GIL."""
        distance = np.bitwise_count(self.matrix ^ query).sum(axis=1, dtype=np.uint16)
        seen, count = set[str](), first
        while len(distance):
            count = min(count, len(distance))
            nearest = np.argpartition(distance, count - 1)[:count] if count < len(distance) else np.arange(count)
            order = nearest[np.argsort(distance[nearest], kind="stable")]
            order = order[self.live[order]]
            batch = [task for task in dict.fromkeys(self.tasks[order].tolist()) if task not in seen]
            seen.update(batch)
            if batch:
                yield batch
            if count == len(distance):
                return
            count *= 4


def _fill(connection: Connection, seqs: np.ndarray, values: np.ndarray) -> None:
    """Read the full vector of each piece of `seqs`, ascending, into its row of `values`; one dropped since its `seq` was
    read keeps zeros, which no query is near."""
    values[:] = 0
    for start in range(0, len(seqs), _BATCH):
        chunk = seqs[start : start + _BATCH]
        found, blob = connection.exec_driver_sql(
            _VALUES_OF, {"seqs": json.dumps(chunk.tolist()), "bytes": values.shape[1] * 2}
        ).one()
        at = start + np.searchsorted(chunk, np.array(json.loads(found), dtype=np.int64))
        values[at] = np.frombuffer(blob or b"", dtype=np.float16).reshape(-1, values.shape[1])


class EmbeddingError(RuntimeError):
    """The embeddings or reranking service did not answer, or none is configured; the message names which."""


class _TextRefused(EmbeddingError):
    """The service answered that it will not embed the text sent."""


class SearchIndex:
    """Each placed task's text and the vectors of its pieces, searched by meaning."""

    def __init__(self, engine: Engine, settings: Search | None = None) -> None:
        self._engine = engine
        self._lock = threading.Lock()
        #: The embedded pieces, read once, with the `_SHAPE` they were read at: the next search reads only the
        #: pieces stored since, whichever process wrote them.
        self._near: _Near | None = None
        self._shape: tuple[int, int] = (0, 0)
        #: The tasks whose stored vectors are of another size than the held ones: the table counts them, the matrix not.
        self._unheld: set[str] = set()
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
        """The index in `engine`'s database, created when absent. `settings` names the embeddings service, if any."""
        index = cls(engine, settings)
        with engine.begin() as connection:
            connection.exec_driver_sql("BEGIN IMMEDIATE")  # a second opener waits here, so one makes the tables
            connection.execute(text(_CREATE_FACETS))
            connection.execute(text(_CREATE))
            connection.execute(text(_CREATE_TITLES))
            connection.execute(text(_CREATE_KEYS))
            connection.execute(text(_CREATE_VECTORS))
            connection.execute(text(_CREATE_FIRSTS))
            connection.execute(text(_CREATE_VALUES))
            connection.execute(text(_CREATE_PENDING))
            if index._url:
                connection.execute(_DROP_OTHER_RECIPES, {"model": index._recipe})
                if index._backfill:
                    unembedded = connection.execute(_UNEMBEDDED, {"model": index._recipe}).scalars().all()
                    if unembedded:
                        connection.execute(_MARK_PENDING, [{"id": _new_id(), "task_id": task} for task in unembedded])
        return index

    def index(self, task: BoardTask, finished_at: float | None = None) -> None:
        """Make the index hold `task` as it is now; a task already held unchanged is left alone.

        `finished_at` is when the task finished, which the feed knows for a task in the done lane; without it a settled
        task finished at its `settled_at` (0, older than any bound, when the board does not say) and any other is open."""
        if finished_at is None and task.settled:
            finished_at = task.settled_at or 0.0
        self.index_fields(
            task.id,  # a BoardTask carries no other id: its key stands for both
            key=task.id,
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
        key: str,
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
        """Make the index hold these fields of the task `task_id` (key `key`) as they are now, as `index` does for a
        task. With `connection` the rows are written in its transaction, so a projector's rows and its index rows commit
        together."""
        facets = {"labels": "\n" + "".join(f"{label}\n" for label in labels), "finished_at": finished_at}
        fields = {
            "key": key,
            "title": title,
            "description": description,
            "criteria": "\n".join(criteria),
            "notes": notes,
            "comments": comments,
        }
        digest = hashlib.sha256("\x1f".join(fields.values()).encode()).hexdigest()
        with self._lock:
            if connection is not None:
                self._write(connection, task_id, facets, fields, lane, digest)
            else:
                with self._engine.begin() as own:
                    self._write(own, task_id, facets, fields, lane, digest)

    def _write(self, connection: Connection, task_id: str, facets: dict, fields: dict, lane: str, digest: str) -> None:
        held = connection.execute(_HELD_FACETS, {"task_id": task_id}).one_or_none()
        if held is not None and held.finished_at is not None and facets["finished_at"] is not None:
            # a finished task keeps its earliest finish: a restart dates a done-lane entry the history lacks now
            facets["finished_at"] = min(held.finished_at, facets["finished_at"])
        if held is None or tuple(held) != tuple(facets.values()):
            connection.execute(_STORE_FACETS, {"id": _new_id(), "task_id": task_id, **facets})
        stored = connection.execute(_HELD, {"task_id": task_id}).one_or_none()
        if stored is not None and stored.digest == digest:
            if stored.lane != lane:
                connection.execute(_RELANE, {"task_id": task_id, "lane": lane})
            return
        # the pieces stored for the old text stay searchable until `embed_pending` replaces them
        connection.execute(
            _UPSERT,
            {
                "id": _new_id(),
                "task_id": task_id,
                "lane": lane,
                "digest": digest,
                "title_key": _title_key(fields["title"]),
                **fields,
            },
        )
        connection.execute(_MARK_PENDING, {"id": _new_id(), "task_id": task_id})

    def remove(self, task_id: str) -> None:
        """Drop `task_id` from the index; a task the index does not hold is a no-op. A piece's values go with it."""
        with self._lock, self._engine.begin() as connection:
            for statement in (_DELETE, _DROP_VECTORS, _CLEAR_PENDING, _DROP_FACETS):
                connection.execute(statement, {"task_id": task_id})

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
        request's trace the query's vector is an `embed` span, catching the held pieces up with the stored ones
        `vectors`, ranking and filtering the tasks by their bits `near`, and scoring them and reading the hits
        `read`."""
        query = " ".join(query.split())
        if not query:
            return []
        limit = max(1, limit)
        tracer = trace.get_tracer("starpulse")
        with tracer.start_as_current_span("embed"):
            unit, bits = self._query_vector(query)
        with tracer.start_as_current_span("vectors"):
            near = self._near_vectors(unit.size)
        filtered, narrowing = _filtered(labels, finished_since, before)
        with self._engine.connect() as connection:
            with tracer.start_as_current_span("near"):
                wanted = limit + _POOL
                ranked = near.ranked(bits, wanted * _FIRST_PIECES)
                kept = self._kept(connection, ranked, wanted, filtered, narrowing)
            with tracer.start_as_current_span("read"):
                return self._scored(connection, near, kept, unit, query, limit, located)

    @staticmethod
    def _kept(
        connection: Connection, ranked: Iterator[list[str]], wanted: int, filtered: str, narrowing: dict
    ) -> list[str]:
        """The first `wanted` `ranked` tasks still indexed that pass `filtered`, checked a batch at a time (most pass,
        so the first batch usually suffices)."""
        kept: list[str] = []
        for batch in ranked:
            passed = connection.exec_driver_sql(
                _NEAR_KEPT.format(filtered=filtered),
                {"candidates": json.dumps(batch), "limit": wanted - len(kept), **narrowing},
            ).scalar_one()
            kept += json.loads(passed)
            if len(kept) == wanted:
                break
        return kept

    def _scored(
        self,
        connection: Connection,
        near: _Near,
        kept: list[str],
        unit: np.ndarray,
        query: str,
        limit: int,
        located: bool,
    ) -> list[dict]:
        """The `limit` best of `kept`, each scored by the nearest of all the pieces `near` holds of it, in the order
        `search` returns."""
        if not kept:
            return []
        held = [near.position[task] for task in kept]
        at = np.fromiter(chain.from_iterable(held), dtype=np.intp)
        # einsum, not `@`: a product through BLAS fans out over every core, which on a busy host costs more than it saves
        similarities = np.einsum("ij,j->i", near.values[at], unit)
        starts = np.cumsum([0, *map(len, held[:-1])])
        best = np.maximum.reduceat(similarities, starts)
        above = np.flatnonzero(best >= _RECALL_FLOOR)
        hits = above[np.argsort(-best[above], kind="stable")][:limit].tolist()  # stable: a tie keeps the bits' order
        if not hits:
            return []
        nearest = [int(starts[hit] + similarities[starts[hit] : starts[hit] + len(held[hit])].argmax()) for hit in hits]
        pieces = near.seqs[at[nearest]].tolist()
        found = json.loads(
            connection.exec_driver_sql(
                _HITS, {"hits": json.dumps([[kept[hit], piece] for hit, piece in zip(hits, pieces, strict=True)])}
            ).scalar_one()
        )
        return [
            {"task": row["task"], "title": row["title"], "lane": row["lane"], "score": float(best[hit])}
            | ({"field": row["field"], "snippet": _snippet(row["snippet"] or row["title"], query)} if located else {})
            for hit, row in zip(hits, found, strict=True)
        ]

    def titled(self, title: str) -> list[dict]:
        """Every task whose title is `title`, ignoring case and spacing, as `{task, title, lane}` by task id."""
        with self._engine.connect() as connection:
            return json.loads(connection.exec_driver_sql(_TITLED, {"title_key": _title_key(title)}).scalar_one())

    def matches(self, query: str, tasks: Sequence[str]) -> dict[str, list[dict]]:
        """For each of `tasks` holding a word starting with one of `query`'s, every field holding one, in `_FIELDS`
        order, as `{field, snippet}`: the text around the words, cut as a hit's is. A task holding none, or not
        indexed, is absent."""
        words = query.split()
        if not words or not tasks:
            return {}
        pattern = re.compile("|".join(rf"(?<!\w){re.escape(word)}" for word in words), re.IGNORECASE)
        with self._engine.connect() as connection:
            found = connection.exec_driver_sql(_MATCHED, {"keys": json.dumps(list(tasks))}).scalar_one()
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
        """Read the stored pieces now, so the first search of a new process does not pay for it; a no-op with none."""
        with self._engine.connect() as connection:
            size = connection.exec_driver_sql(_SIZE, {"model": self._recipe}).scalar()
        if size:
            self._near_vectors(size)

    def _near_vectors(self, size: int) -> _Near:
        """Every embedded piece whose vector is `size` numbers, read again only for the pieces any process has stored or
        dropped since the last read (all of them the first time). The shape is read before the pieces, so a write
        between the two is read again next time, never missed."""
        with self._refreshing:
            held = self._near
            if held is not None and held.values.shape[1] != size:
                held = None
            with self._engine.connect() as connection:
                shape = tuple(connection.exec_driver_sql(_SHAPE, {"model": self._recipe}).one())
                if held is not None and shape == self._shape:
                    return held
            near, odd = self._read_near(held, 0 if held is None else self._shape[1], size)
            unheld = odd | (set() if held is None else self._unheld - near.position.keys())
            if len(near.position) + len(unheld) > shape[0]:  # a task's pieces were dropped since
                with self._engine.connect() as connection:
                    kept = set(
                        json.loads(connection.exec_driver_sql(_EMBEDDED_TASKS, {"model": self._recipe}).scalar_one())
                    )
                near, unheld = near.without(near.position.keys() - kept), unheld & kept
            self._near, self._shape, self._unheld = near, shape, unheld
            return near

    def _read_near(self, held: _Near | None, newest: int, size: int) -> tuple[_Near, set[str]]:
        """`held` with the pieces stored after `seq` `newest` appended, or every piece when nothing is held, and the tasks
        read whose vectors are of another size, which it holds no longer."""
        words = (size + 63) // 64
        bounds = {"model": self._recipe, "newest": newest, "width": words * 8, "bytes": size * 2}
        with self._engine.connect() as connection:
            tasks, seqs, blob = connection.exec_driver_sql(_EMBEDDED_SINCE, bounds).one()
            odd = set(json.loads(connection.exec_driver_sql(_ODD_SINCE, bounds).scalar_one()))
            held_tasks = np.array(json.loads(tasks), dtype=object)
            seqs = np.array(json.loads(seqs), dtype=np.int64)
            if held is None or len(held.live) + len(seqs) > len(held.buffer):
                held = _Near.copied(held, len(seqs), size)
            _fill(connection, seqs, held.values[len(held.live) :][: len(seqs)])
        near = held.appended(held_tasks, seqs, np.frombuffer(blob or b"", dtype=np.uint64).reshape(-1, words))
        return near.without(odd & near.position.keys()), odd

    def drop_pending(self) -> None:
        """Leave every task now awaiting vectors without them until it changes again."""
        with self._lock, self._engine.begin() as connection:
            connection.exec_driver_sql(f"DELETE FROM {_PENDING_TABLE}")

    def embed_pending(self) -> int:
        """Embed the pieces of every task changed since its pieces were stored, reusing a piece whose text is
        unchanged, and return how many tasks were stored; 0 with no embeddings service configured. A service that
        fails raises `EmbeddingError` and leaves the rest pending; a task whose text it refuses stays pending for a
        later pass while this one goes on to the others."""
        stored = 0
        refused: list[str] = []
        while self._url:
            with self._engine.connect() as connection:
                task = connection.execute(_PENDING, {"refused": json.dumps(refused)}).one_or_none()
                if task is None:
                    break
                held = {
                    digest: (bytes.fromhex(bits), bytes.fromhex(vector))
                    for digest, bits, vector in json.loads(
                        connection.execute(_HELD_PIECES, {"task_id": task.task_id, "model": self._recipe}).scalar_one()
                    )
                }
            fields = task._mapping
            try:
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
            except _TextRefused as exc:
                if not refused:
                    # Refused too: the service refuses every text, so this raises and the caller backs off.
                    self._embed(["ok"])
                logger.warning("StarPulse: cannot embed task %s for search: %s", task.task_id, exc)
                refused.append(task.task_id)
                continue
            keys = {"task_id": task.task_id, "model": self._recipe}
            now = time.time_ns() // 1000
            with self._engine.begin() as connection:
                if not connection.execute(_CLAIM, {**keys, "digest": task.digest}).rowcount:
                    continue  # replaced or removed since it was read: the next read takes it as it is now
                connection.execute(_DROP_VECTORS, {"task_id": task.task_id})
                rows = [{**keys, **piece, "id": _new_id(), "value_id": _new_id(), "now": now} for piece in pieces]
                connection.execute(_STORE_PIECE, rows)
                connection.execute(_STORE_VALUE, rows)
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
            with (
                trace.get_tracer("starpulse").start_as_current_span("rerank", attributes={"documents": len(documents)}),
                urllib.request.urlopen(self._request(settings.rerank_url, body), timeout=_RERANK_TIMEOUT) as response,
            ):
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
            refused = isinstance(exc, urllib.error.HTTPError) and exc.code in _REFUSING
            failure = _TextRefused if refused else EmbeddingError
            raise failure(f"the embeddings service at {self._url} failed: {exc}") from exc
        numbers = all(isinstance(v, list) and v and all(isinstance(x, int | float) for x in v) for v in vectors)
        if len(vectors) != len(texts) or not numbers:
            raise EmbeddingError(
                f"the embeddings service at {self._url} did not answer with one vector of numbers per text"
            )
        return vectors
