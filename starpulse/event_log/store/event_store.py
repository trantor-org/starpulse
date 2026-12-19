"""A task's write: its Events folded onto its row, checked against the row's version."""

import re
import time
import uuid
from collections.abc import Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass
from functools import cache
from typing import TYPE_CHECKING, Any, cast

from sqlalchemy import Connection, Engine
from sqlalchemy.exc import IntegrityError

from starpulse.contracts.writer import writer
from starpulse.event_log import changes, moments
from starpulse.event_log.pinned import connected
lazy from starpulse.event_log.readmodel import rows
lazy from starpulse.event_log.readmodel.fold_appended import fold_appended

UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")

if TYPE_CHECKING:
    import sqlite3

    from pydantic import JsonValue, TypeAdapter

    from starpulse.contracts.refusals import InvalidBody

#: An Event's payload: what its JSON column holds.
type Payload = Mapping[str, JsonValue]


class StaleVersion(Exception):
    """A write named a version the row no longer has; the caller rereads the row and decides again."""


class InvalidPayload(ValueError):
    """A write carried an Event whose payload breaks its subject's model; nothing was written. A payload its model
    refuses also carries that `invalid` body."""

    def __init__(self, message: str, invalid: InvalidBody | None = None) -> None:
        super().__init__(message)
        self.invalid = invalid


@dataclass(frozen=True)
class NewEvent:
    type: str
    payload: Payload
    actor: str
    writer: str
    definition_hash: str | None = None
    causation_id: str | None = None
    correlation_id: str | None = None
    by: str | None = None
    """Who the Task's row names as its last writer; None takes the request's writer, "" outside one. An import names ""."""


@dataclass(frozen=True)
class StoredEvent:
    """An Event a write folded onto its row: held by the writer that made it, never stored."""

    event_id: str
    subject_kind: str
    subject_id: str
    version: int
    type: str
    at: float
    actor: str
    writer: str
    definition_hash: str | None
    causation_id: str | None
    correlation_id: str | None
    payload: Payload
    position: int = 0
    """The Event's place in the order every Task's Events were written in: the `seq` its row holds once it folds it."""
    by: str = ""


class EventStore:
    """Writes a Task's Events by folding them onto its row. A write is a compare-and-swap on the row's version and fails
    closed: it raises rather than lose an Event. No Event is kept: the row is the Task's record."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def append(
        self,
        subject_kind: str,
        subject_id: str,
        expected_version: int,
        events: Sequence[NewEvent],
        *,
        at: float | None = None,
        connection: Connection | None = None,
        fold: bool = True,
        standing: tuple[str, int] | None | bool = False,
    ) -> list[StoredEvent]:
        """Write `events` as the versions after `expected_version`, the version of the row the caller read (0 for a new
        task). Raises `StaleVersion` when the row has moved. With `connection`, the write joins the caller's
        transaction, and `standing` is the `rows.head` it read there (None for a task with no row), which saves the
        write reading it again. The Events fold onto the Task's row in the same transaction, unless `fold` is false: its caller saves
        the row itself."""
        if subject_kind != "task":
            raise ValueError(f"{subject_kind} has no Events: only a task is written through the store")
        for event in events:
            _check(event.type, event.payload)
        at = time.time() if at is None else at
        written = [
            {
                "event_id": uuid.uuid4().hex,
                "subject_kind": subject_kind,
                "subject_id": subject_id,
                "version": expected_version + offset,
                "type": event.type,
                "at": at,
                "actor": event.actor,
                "writer": event.writer,
                "by": writer() if event.by is None else event.by,
                "definition_hash": event.definition_hash,
                "causation_id": event.causation_id,
                "correlation_id": event.correlation_id,
                "payload": deepcopy(dict(event.payload)),
            }
            for offset, event in enumerate(events, start=1)
        ]
        try:
            if connection is None:
                with self._engine.begin() as db:
                    return self._write(db, subject_id, expected_version, written, fold)
            return self._write(connection, subject_id, expected_version, written, fold, standing)
        except IntegrityError as exc:
            raise StaleVersion(f"{subject_id} moved past version {expected_version}") from exc

    @staticmethod
    def check(events: Sequence[NewEvent]) -> None:
        """Raise `InvalidPayload` for an Event whose payload its type does not take, as `append` does before it writes: a caller
        about to take the write lock calls it first, so the first call's building of the payload models is not under the lock."""
        for event in events:
            _check(event.type, event.payload)

    def head(self, subject_kind: str, subject_id: str) -> int:
        """The Task's row version, 0 when it has none."""
        with connected(self._engine) as db:
            return self.head_in(db, subject_kind, subject_id)

    @staticmethod
    def head_in(db: Connection, subject_kind: str, subject_id: str) -> int:
        """`head` read inside the caller's transaction `db`."""
        found = rows.head(db, subject_id) if subject_kind == "task" else None
        return found[1] if found else 0

    def row(self, subject_kind: str, subject_id: str) -> dict[str, Any] | None:
        """The Task's row as stored, or None when it has none."""
        if subject_kind != "task":
            return None
        with connected(self._engine) as db:
            return rows.load_at(db, subject_id)[0]

    def _write(
        self,
        db: Connection,
        subject_id: str,
        expected_version: int,
        written: list[dict[str, Any]],
        fold: bool,
        standing: tuple[str, int] | None | bool = False,
    ) -> list[StoredEvent]:
        # pysqlite begins no transaction for a read: the write lock is taken before the version is read, so no other
        # write lands between that read and the swap.
        if not cast("sqlite3.Connection", db.connection.dbapi_connection).in_transaction:
            db.exec_driver_sql("BEGIN IMMEDIATE")
        written = self._swap(db, subject_id, expected_version, written, standing)
        stored = [_stored(row) for row in written]
        moments.raise_events(db, written)  # the Events and the moments they raise land together, or neither does
        changes.raise_change(
            db,
            changes.TASKS,
            {
                "task": subject_id,
                "writer": written[-1]["actor"] if written else "",
                "fields": _changed_fields(written),
                "version": written[-1]["version"] if written else expected_version,
            },
        )
        if fold:
            fold_appended(db, stored)  # and the row they leave
        return stored

    @staticmethod
    def _swap(
        db: Connection,
        subject_id: str,
        expected: int,
        written: list[dict[str, Any]],
        standing: tuple[str, int] | None | bool = False,
    ) -> list[dict[str, Any]]:
        """`written` placed on the Task's row: its subject the row's UUID, its versions after `expected`, each at the
        next position past every Event written; a new Task also gets the `TaskKeyed` Event that names its key. The row's
        version is swapped from `expected` to the last, so a write racing this one fails."""
        found = rows.head(db, subject_id) if isinstance(standing, bool) else standing
        subject, head = found or (subject_id, 0)
        if head != expected:
            raise StaleVersion(f"{subject_id} is at version {head}, not {expected}")
        if found is None and (minted := _minted(subject_id, written)):
            keyed = written[0] | {
                "event_id": uuid.uuid4().hex,
                "version": 1,
                "type": "TaskKeyed",
                "payload": {"key": subject_id},
            }
            written, subject = [keyed, *({**row, "version": row["version"] + 1} for row in written)], minted
        if not written:
            return []
        if found is not None and not rows.swap_version(db, subject, expected, written[-1]["version"]):
            raise StaleVersion(f"{subject_id} moved past version {expected}")
        newest = rows.newest_seq(db)
        return [row | {"subject_id": subject, "id": newest + place} for place, row in enumerate(written, start=1)]


def _minted(subject_id: str, written: list[dict[str, Any]]) -> str | None:
    """The UUID a new task is stored under: the one its first Event's `uuid` holds, none for a task already named by a
    UUID or one whose first Event holds none."""
    if UUID.fullmatch(subject_id) or not written:
        return None
    minted = written[0]["payload"].get("uuid")
    return minted if isinstance(minted, str) and UUID.fullmatch(minted) else None


# Built on the first write, so a board read never loads pydantic.
@cache
def _models() -> Mapping[str, TypeAdapter[Any]]:
    from pydantic import TypeAdapter

    from starpulse.contracts.task_events import PAYLOADS

    return {type: TypeAdapter(model) for type, model in PAYLOADS.items()}


def _check(type: str, payload: Mapping[str, Any]) -> None:
    from pydantic import ValidationError

    if (model := _models().get(type)) is None:
        raise InvalidPayload(f"{type} is no task Event type")
    try:
        model.validate_python(dict(payload), strict=True)
    except ValidationError as error:
        from starpulse.contracts.refusals import InvalidBody

        invalid = InvalidBody.of(error)
        raise InvalidPayload(
            f"{type} payload refused: {invalid.model_dump_json(exclude_unset=True)}", invalid
        ) from error


def _stored(row: Mapping[str, Any]) -> StoredEvent:
    values = {name: row[name] for name in StoredEvent.__dataclass_fields__ if name != "position"}
    return StoredEvent(position=row["id"], **values)


def _changed_fields(written: Sequence[Mapping[str, Any]]) -> list[str]:
    # each field an edit set, and the type of every other Event: what a count of the writes groups by
    return sorted(
        {
            name
            for row in written
            for name in (row["type"] == "FieldsEdited" and row["payload"].get("changes") or (row["type"],))
        }
    )
