"""The event store's envelope, its append and its read."""

import json
import logging
import re
import time
import uuid
from collections.abc import Callable, Collection, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, replace
from functools import cache
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    ColumnElement,
    Connection,
    Engine,
    ScalarSelect,
    bindparam,
    func,
    insert,
    literal_column,
    select,
    text,
)
from sqlalchemy.exc import IntegrityError, OperationalError

from starpulse.event_log import fixed_sql, moments
from starpulse.event_log.store.tables import NEWEST_EVENT, stream_events
lazy from starpulse.event_log.readmodel.fold_appended import fold_appended

logger = logging.getLogger(__name__)
_EVENTS = f'"{stream_events.name}"'
_OF_STREAM = (
    stream_events.c.subject_kind == bindparam("kind"),
    stream_events.c.subject_id == bindparam("subject"),
)
#: `_STREAM` of many streams at once, each past its own version, bound as one JSON object of version by stream.
_STREAMS = (
    f"SELECT {fixed_sql.columns(stream_events)} FROM (SELECT key AS stream, value AS held FROM json_each(:after)) "
    f'CROSS JOIN {_EVENTS} ON "subject_kind" = :kind AND "subject_id" = stream AND "version" > held ORDER BY "version"'
)
_FIRST_OF_TYPE = (
    f"SELECT {fixed_sql.columns(stream_events)} FROM {_EVENTS} "
    'WHERE "subject_kind" = :kind AND "subject_id" = :subject AND "type" = :type ORDER BY "version" LIMIT 1'
)
_OF_TYPE = select(func.count()).where(*_OF_STREAM, stream_events.c.type == bindparam("type"))
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
#: The key a `TaskKeyed` Event carries, spelled as `ix_stream_events_task_key` indexes it.
_KEY = literal_column("json_extract(payload, '$.key')")


def stream_keyed(key: str | ColumnElement) -> ScalarSelect[str]:
    """The task stream whose `TaskKeyed` Event carries `key`, the newest when several do, as a scalar subquery: null for
    a key no stream carries."""
    keyed = select(stream_events.c.subject_id).where(stream_events.c.type == "TaskKeyed", _KEY == key)
    return keyed.order_by(stream_events.c.id.desc()).limit(1).scalar_subquery()


def streams_keyed(db: Connection, keys: Collection[str]) -> dict[str, str]:
    """`stream_keyed` of each of `keys` some stream carries, in one read."""
    found = (
        select(stream_events.c.subject_id, _KEY)
        .where(stream_events.c.type == "TaskKeyed", _KEY.in_(list(keys)))
        .order_by(stream_events.c.id)
    )
    return {key: subject for subject, key in db.execute(found)}  # the newest of several wins


def keyed_sql(key: str) -> str:
    """The SQL of `stream_keyed` for the key the SQL `key` names, to resolve a key inside a read of many."""
    return (
        f"SELECT subject_id FROM {_EVENTS} WHERE type = 'TaskKeyed' AND json_extract(payload, '$.key') = {key} "
        "ORDER BY id DESC LIMIT 1"
    )


#: The `stream_keyed` of a key: the partial index `ix_stream_events_task_key` serves it, which needs the type as a literal.
_KEYED = keyed_sql(":key")
#: The stream `:subject` names under `:kind`, as `stream_of` finds it, inside the statement that reads the stream: a task
#: named by its key is the stream whose `TaskKeyed` Event carries it, any other name is its own.
_STREAM_NAMED = f"coalesce(CASE :kind WHEN 'task' THEN ({keyed_sql(':subject')}) END, :subject)"
#: Fixed SQL, so a cold worker's read builds and compiles no statement (`fixed_sql`).
_STREAM = (
    f"SELECT {fixed_sql.columns(stream_events)} FROM {_EVENTS} "
    f'WHERE "subject_kind" = :kind AND "subject_id" = {_STREAM_NAMED} AND "version" > :after ORDER BY "version"'
)
_HEAD = (
    f'SELECT coalesce(max("version"), 0) FROM {_EVENTS} WHERE "subject_kind" = :kind AND "subject_id" = {_STREAM_NAMED}'
)
#: `CROSS JOIN` keeps the asked names outermost, so each seeks its own stream by index; the names are selected in a
#: subquery because `json_each` has an `id` column of its own.
_OF_TYPE_AMONG = (
    f"SELECT asked, {fixed_sql.columns(stream_events)} FROM (SELECT value AS asked FROM json_each(:subjects)) "
    f"CROSS JOIN {_EVENTS} ON subject_kind = :kind AND subject_id = "
    f'coalesce(CASE :kind WHEN \'task\' THEN ({keyed_sql("asked")}) END, asked) AND "type" = :type ORDER BY "version"'
)
_NAMED = "SELECT subject_id AS name FROM stream_events WHERE subject_kind = :kind AND subject_id >= :lo{n} AND subject_id < :hi{n}"
#: The highest N among the `name`s selected, and the newest Event id, in one row of one snapshot.
_MAX_NUMBER = (
    f"SELECT max(CAST(substr(name, :cut) AS INTEGER)), ({NEWEST_EVENT}) FROM ({{names}}) "
    "WHERE lower(name) GLOB :glob AND substr(name, :cut) NOT GLOB '*[^0-9]*'"
)
_KEY_NAMES = "SELECT json_extract(payload, '$.key') FROM stream_events WHERE "
_HIGHEST = text(
    _MAX_NUMBER.format(
        names=f"{' UNION ALL '.join(_NAMED.format(n=n) for n in range(3))} UNION ALL {_KEY_NAMES}type = 'TaskKeyed'"
    )
)
#: The same over the Events past `:after` alone, a rowid range read: the unary `+` keeps the planner off the indexes.
_HIGHEST_SINCE = text(
    _MAX_NUMBER.format(
        names="SELECT subject_id AS name FROM stream_events WHERE id > :after AND +subject_kind = :kind "
        "AND substr(subject_id, 1, :cut - 1) IN (:lo0, :lo1, :lo2) "
        f"UNION ALL {_KEY_NAMES}id > :after AND +type = 'TaskKeyed'"
    )
)
_KEYS = text(
    "SELECT subject_id, json_extract(payload, '$.key') FROM stream_events WHERE subject_kind = 'task' AND type = 'TaskKeyed' AND subject_id IN :subjects"
).bindparams(bindparam("subjects", expanding=True))


def stream_of(db: Connection, subject_kind: str, subject_id: str) -> str:
    """The `subject_id` a stream is stored under: a task named by its key is the UUID stream whose `TaskKeyed` Event
    carries the key, and any other name, a key no stream carries included, is its own stream."""
    if subject_kind != "task" or UUID.fullmatch(subject_id):
        return subject_id
    return db.exec_driver_sql(_KEYED, {"key": subject_id}).scalar() or subject_id


def _minted(subject_kind: str, subject_id: str, rows: list[dict[str, Any]]) -> str | None:
    """The UUID a new task stream is stored under: the one its first Event's `uuid` holds, none for another kind, a
    stream already named by a UUID or one whose first Event holds none."""
    if subject_kind != "task" or UUID.fullmatch(subject_id) or not rows:
        return None
    minted = rows[0]["payload"].get("uuid")
    return minted if isinstance(minted, str) and UUID.fullmatch(minted) else None


class CannotUpcast(ValueError):
    """A stored payload cannot be read as the current model."""


class LegacyStream(Exception):
    """An append named a stream that holds an Event no upcast reaches."""


if TYPE_CHECKING:
    from pydantic import JsonValue, TypeAdapter

#: An Event's payload: what its JSON column holds.
type Payload = Mapping[str, JsonValue]


class StaleVersion(Exception):
    """An append named a head the stream no longer has; the caller rereads the stream and decides again."""


class InvalidPayload(ValueError):
    """An append carried an Event whose payload breaks its subject's model; nothing was appended."""


@dataclass(frozen=True)
class NewEvent:
    type: str
    payload: Payload
    actor: str
    writer: str
    schema_version: int | None = None
    """The version the payload is written at; None stamps the newest version the registered upcasters reach."""
    definition_hash: str | None = None
    causation_id: str | None = None
    correlation_id: str | None = None


@dataclass(frozen=True)
class StoredEvent:
    event_id: str
    subject_kind: str
    subject_id: str
    version: int
    type: str
    schema_version: int
    at: float
    actor: str
    writer: str
    definition_hash: str | None
    causation_id: str | None
    correlation_id: str | None
    payload: Payload
    position: int = 0
    """The Event's place in the order every stream was appended in; 0 on an Event not yet stored."""
    legacy: str = ""
    """Why no upcast reads this Event as the current model, empty when one does; set on read, never stored."""


MIGRATED = "Migrated"
"""The Event type a migration appends once a stream reads as the current model again."""
MIGRATION = "migration"
"""The actor and writer of a migration's Events, which change no Task's last-changed time."""


class Upcasters:
    """How a stored payload of an older schema version reads as the newest: one function per (type, version), applied
    in turn. Stored Events are never rewritten. A step that raises `CannotUpcast` leaves the Event as stored and marks
    it legacy."""

    def __init__(self) -> None:
        self._steps: dict[tuple[str, int], Callable[[dict[str, Any]], dict[str, Any]]] = {}

    def register(self, type: str, from_version: int, upcast: Callable[[dict[str, Any]], dict[str, Any]]) -> None:
        """Read a `type` payload of `from_version` as `from_version + 1` through `upcast`."""
        self._steps[(type, from_version)] = upcast

    def current(self, type: str) -> int:
        """The newest schema version the registered steps reach for `type`, 1 when none does."""
        return max((version + 1 for kind, version in self._steps if kind == type), default=1)

    def read(self, type: str, version: int, payload: Mapping[str, Any]) -> tuple[int, dict[str, Any]]:
        """A `type` payload of `version` read at the newest schema version; raises `CannotUpcast` when a step cannot."""
        payload = deepcopy(dict(payload))
        while (step := self._steps.get((type, version))) is not None:
            payload, version = step(payload), version + 1
        return version, payload

    def apply(self, event: StoredEvent) -> StoredEvent:
        """`event` read at the newest schema version the registered steps reach, or marked legacy when a step cannot."""
        if (event.type, event.schema_version) not in self._steps:
            return event
        try:
            version, payload = self.read(event.type, event.schema_version, event.payload)
        except CannotUpcast as reason:
            return replace(event, legacy=str(reason))
        return replace(event, schema_version=version, payload=payload)

    def __bool__(self) -> bool:
        return bool(self._steps)


UPCASTERS = Upcasters()


class EventStore:
    """The streams in one database. An append is a compare-and-swap on the stream head and fails closed: it raises
    rather than lose an Event."""

    def __init__(self, engine: Engine, upcasters: Upcasters | None = None) -> None:
        self._engine = engine
        self._upcasters = UPCASTERS if upcasters is None else upcasters

    def _as_read(self, event: NewEvent) -> Mapping[str, Any] | None:
        # what a reader sees: an older schema version upcast, None when it reads legacy (its migration's concern)
        if not event.schema_version:
            return event.payload
        try:
            return self._upcasters.read(event.type, event.schema_version, event.payload)[1]
        except CannotUpcast:
            return None

    def append(
        self,
        subject_kind: str,
        subject_id: str,
        expected_version: int,
        events: Sequence[NewEvent],
        *,
        at: float | None = None,
        connection: Connection | None = None,
        legacy: str | None = None,
        fold: bool = True,
    ) -> list[StoredEvent]:
        """Write `events` as the versions after `expected_version`, the head the caller read (0 for a new stream).
        Raises `StaleVersion` when the head has moved. With `connection`, the write joins the caller's transaction, so
        appends to several streams commit or roll back together. A caller that holds why the stream reads legacy (its
        row's `legacy`, empty for none) gives it as `legacy`, so the append reads no Events to find out. A Task's Events
        also fold onto its row in the same transaction, unless `fold` is false: its caller saves the row itself."""
        for event in events:
            _check(subject_kind, event.type, self._as_read(event))
        at = time.time() if at is None else at
        if (
            self._upcasters
            and not any(event.type == MIGRATED for event in events)
            and (reason := (self.legacy(subject_kind, subject_id) if legacy is None else legacy))
        ):
            raise LegacyStream(f"{subject_id} is legacy and takes no write until it is migrated: {reason}")
        rows = [
            {
                "event_id": uuid.uuid4().hex,
                "subject_kind": subject_kind,
                "subject_id": subject_id,
                "version": expected_version + offset,
                "type": event.type,
                "schema_version": event.schema_version or self._upcasters.current(event.type),
                "at": at,
                "actor": event.actor,
                "writer": event.writer,
                "definition_hash": event.definition_hash,
                "causation_id": event.causation_id,
                "correlation_id": event.correlation_id,
                "payload": dict(event.payload),
            }
            for offset, event in enumerate(events, start=1)
        ]
        try:
            if connection is None:
                with self._engine.begin() as db:
                    return self._write(db, subject_kind, subject_id, expected_version, rows, fold)
            return self._write(connection, subject_kind, subject_id, expected_version, rows, fold)
        except IntegrityError as exc:
            raise StaleVersion(f"{subject_kind} {subject_id} moved past version {expected_version}") from exc

    def _write(
        self,
        db: Connection,
        subject_kind: str,
        subject_id: str,
        expected_version: int,
        rows: list[dict[str, Any]],
        fold: bool,
    ) -> list[StoredEvent]:
        rows, positions = self._insert(db, subject_kind, subject_id, expected_version, rows)
        stored = [self._upcasters.apply(_stored(row | {"id": positions[row["event_id"]]})) for row in rows]
        if subject_kind == "task":
            moments.raise_events(db, rows)  # the Events and the moments they raise land together, or neither does
            if fold:
                try:
                    with db.begin_nested():
                        fold_appended(db, stored)  # and the row they leave
                except OperationalError as error:
                    if "no such table: tasks" not in str(error):
                        raise  # a store that predates its rows (a migration's append) has none to save
                    logger.warning("%s %s appended with no task rows to fold onto: %s", subject_kind, subject_id, error)
        return stored

    def _insert(
        self, db: Connection, subject_kind: str, subject_id: str, expected_version: int, rows: list[dict[str, Any]]
    ) -> tuple[list[dict[str, Any]], dict[str, int]]:
        subject = stream_of(db, subject_kind, subject_id)
        head = self._head(db, subject_kind, subject)
        if head != expected_version:
            raise StaleVersion(f"{subject_kind} {subject_id} is at version {head}, not {expected_version}")
        if subject == subject_id and not head and (minted := _minted(subject_kind, subject_id, rows)):
            keyed = rows[0] | {
                "event_id": uuid.uuid4().hex,
                "version": 1,
                "type": "TaskKeyed",
                "schema_version": 1,
                "payload": {"key": subject_id},
            }
            rows, subject = [keyed, *({**row, "version": row["version"] + 1} for row in rows)], minted
        rows = [row | {"subject_id": subject} for row in rows]
        db.execute(insert(stream_events), rows)
        ids = select(stream_events.c.event_id, stream_events.c.id).where(
            stream_events.c.event_id.in_([row["event_id"] for row in rows])
        )
        return rows, dict(db.execute(ids).all())

    def read(self, subject_kind: str, subject_id: str, after: int = 0) -> list[StoredEvent]:
        """The stream's Events after version `after`, in order, at their newest schema version."""
        with self._engine.connect() as db:
            return self.read_in(db, subject_kind, subject_id, after)

    def read_in(self, db: Connection, subject_kind: str, subject_id: str, after: int = 0) -> list[StoredEvent]:
        """`read` inside the caller's transaction `db`."""
        found = db.exec_driver_sql(_STREAM, {"kind": subject_kind, "subject": subject_id, "after": after}).mappings()
        return [self._upcasters.apply(_stored(fixed_sql.decode(stream_events, row))) for row in found]

    def read_each(self, subject_kind: str, after: Mapping[str, int]) -> dict[str, list[StoredEvent]]:
        """`read` of each stream `after` names past the version it gives, in one query however many (after the one that
        finds the task streams); a stream with none answers an empty list."""
        with self._engine.connect() as db:
            keyed = streams_keyed(db, after) if subject_kind == "task" else {}
            streams = {subject_id: keyed.get(subject_id, subject_id) for subject_id in after}
            bound: dict[str, int] = {}  # a stream asked for under two names is read from the older version
            for subject_id, version in after.items():
                bound[streams[subject_id]] = min(version, bound.get(streams[subject_id], version))
            held: dict[str, list[StoredEvent]] = {stream: [] for stream in bound}
            asked = {"kind": subject_kind, "after": json.dumps(bound)}
            for row in db.exec_driver_sql(_STREAMS, asked).mappings():
                event = self._upcasters.apply(_stored(fixed_sql.decode(stream_events, row)))
                held[event.subject_id].append(event)
        return {name: [event for event in held[streams[name]] if event.version > after[name]] for name in streams}

    def first(self, subject_kind: str, subject_id: str, type: str) -> StoredEvent | None:
        """The stream's first Event of `type`, as `read` answers it, without reading the rest; None when it holds none."""
        with self._engine.connect() as db:
            named = {"kind": subject_kind, "subject": stream_of(db, subject_kind, subject_id), "type": type}
            row = db.exec_driver_sql(_FIRST_OF_TYPE, named).mappings().first()
        return None if row is None else self._upcasters.apply(_stored(fixed_sql.decode(stream_events, row)))

    def read_type(self, subject_kind: str, subject_ids: Collection[str], type: str) -> dict[str, list[StoredEvent]]:
        """The Events of `type` each of `subject_ids` holds, in order and as `read` answers them, read for all the streams
        in one query; a stream holding none answers an empty list."""
        held: dict[str, list[StoredEvent]] = {subject_id: [] for subject_id in subject_ids}
        asked = {"subjects": json.dumps(list(held)), "kind": subject_kind, "type": type}
        with self._engine.connect() as db:
            for row in db.exec_driver_sql(_OF_TYPE_AMONG, asked).mappings():
                event = _stored(fixed_sql.decode(stream_events, row))
                held[row["asked"]].append(self._upcasters.apply(event))
        return held

    def read_after(self, subject_kind: str, position: int, limit: int = 1000) -> list[StoredEvent]:
        """Up to `limit` Events of every `subject_kind` stream after `position`, in the order they were appended."""
        # the unary `+` keeps the kind off its index: a rowid range past `position`, not a sort of every Event of the kind
        kind = literal_column(f"+{stream_events.name}.subject_kind")
        query = (
            select(stream_events)
            .where(kind == subject_kind, stream_events.c.id > position)
            .order_by(stream_events.c.id)
            .limit(limit)
        )
        with self._engine.connect() as db:
            return [self._upcasters.apply(_stored(row)) for row in db.execute(query).mappings()]

    def legacy(self, subject_kind: str, subject_id: str) -> str:
        """Why the stream reads legacy, empty when it does not: the reason of the newest Event no upcast reaches, unless a
        `Migrated` Event follows it."""
        reason = ""
        for event in self.read(subject_kind, subject_id):
            reason = "" if event.type == MIGRATED else event.legacy or reason
        return reason

    def count(self, subject_kind: str, subject_id: str, type: str) -> int:
        """How many of the stream's Events are of `type`, counted without reading them: an upcast never changes a type."""
        with self._engine.connect() as db:
            subject = stream_of(db, subject_kind, subject_id)
            return db.execute(_OF_TYPE, {"kind": subject_kind, "subject": subject, "type": type}).scalar_one()

    def head(self, subject_kind: str, subject_id: str) -> int:
        """The stream's newest version, 0 when it has none."""
        with self._engine.connect() as db:
            return self._head(db, subject_kind, subject_id)

    def head_in(self, db: Connection, subject_kind: str, subject_id: str) -> int:
        """`head` read inside the caller's transaction `db`."""
        return self._head(db, subject_kind, subject_id)

    def count_in(self, db: Connection, subject_kind: str, subject_id: str, type: str) -> int:
        """How many Events of `type` the stream holds, read inside the caller's transaction `db`."""
        query = select(func.count()).where(*_OF_STREAM, stream_events.c.type == type)
        return db.execute(
            query, {"kind": subject_kind, "subject": stream_of(db, subject_kind, subject_id)}
        ).scalar_one()

    def heads(self, subject_kind: str) -> dict[str, int]:
        """The newest version of every stream of `subject_kind`, in one query."""
        query = (
            select(stream_events.c.subject_id, func.max(stream_events.c.version))
            .where(stream_events.c.subject_kind == subject_kind)
            .group_by(stream_events.c.subject_id)
        )
        with self._engine.connect() as db:
            return {subject: version for subject, version in db.execute(query)}

    def highest_numbered(self, subject_kind: str, prefix: str, after: int = 0) -> tuple[int, int]:
        """The highest N of a `<prefix>-N` any stream of `subject_kind` is stored under, in its lower, upper or capitalized
        case, or any `TaskKeyed` Event names, in any case, 0 when none, and the newest Event id read; one aggregate row,
        never a row per stream, which sqlite3 hands over one GIL retake at a time. With `after`, only the Events past
        that id are read; without it, a stream name is read by index range, never every Event."""
        glob = "".join(f"[{char}]" if char in "*?[" else char for char in prefix.lower())
        cased = [f"{case}-" for case in (prefix.lower(), prefix.upper(), prefix.capitalize())]
        ranges = {
            f"{edge}{n}": name for n, low in enumerate(cased) for edge, name in (("lo", low), ("hi", f"{low[:-1]}."))
        }
        bound = {"kind": subject_kind, "glob": f"{glob}-[0-9]*", "cut": len(prefix) + 2, "after": after, **ranges}
        with self._engine.connect() as db:
            highest, last = db.execute(_HIGHEST_SINCE if after else _HIGHEST, bound).one()
        return highest or 0, last or 0

    @staticmethod
    def keys_of(db: Connection, subjects: Collection[str]) -> dict[str, str]:
        """The key each of the task streams `subjects` carries in its `TaskKeyed` Event; a stream with none is left out."""
        return dict(db.execute(_KEYS, {"subjects": list(subjects)}).all())

    @staticmethod
    def _head(db: Connection, subject_kind: str, subject_id: str) -> int:
        return db.exec_driver_sql(_HEAD, {"kind": subject_kind, "subject": subject_id}).scalar_one()


# Built on a kind's first append, so a board read never loads pydantic.
@cache
def _models(subject_kind: str) -> Mapping[str, TypeAdapter[Any]] | None:
    if subject_kind != "task":
        return None
    from pydantic import TypeAdapter

    from starpulse.contracts.task_events import PAYLOADS

    return {type: TypeAdapter(model) for type, model in PAYLOADS.items()}


def _check(subject_kind: str, type: str, payload: Mapping[str, Any] | None) -> None:
    if (models := _models(subject_kind)) is None:
        return
    from pydantic import ValidationError

    if (model := models.get(type)) is None:
        raise InvalidPayload(f"{type} is no {subject_kind} Event type")
    if payload is None:
        return
    try:
        model.validate_python(dict(payload), strict=True)
    except ValidationError as error:
        fields = "; ".join(f"{'.'.join(map(str, item['loc']))}: {item['msg']}" for item in error.errors())
        raise InvalidPayload(f"{type} payload refused at {fields}") from error


def _stored(row: Mapping[str, Any]) -> StoredEvent:
    values = {name: row[name] for name in StoredEvent.__dataclass_fields__ if name not in ("position", "legacy")}
    return StoredEvent(position=row.get("id", 0), **values)
