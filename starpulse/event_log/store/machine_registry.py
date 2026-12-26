"""The machine registry: every compiled definition kept by its hash, one active per machine.

A command is validated against the active version and its Event records that version's hash, so a replay reads each
Event under the definition that wrote it. The Board crate's `activation` rules make the registry's writes: a change that
drops a State holding live Tasks is accepted only with a `migrations` mapping, which moves every affected Task in the
transaction that activates the new version, and that transaction raises one `machine-definition` `ACTIVATED` entry on
`machine:events`, which the NATS bridge publishes, so a reader that caches a definition drops it on the event.

A version's hash is its definition's digest, which ignores much of a document, a State's label among it. A document
that differs from the one kept under that digest gets a hash of the digest and itself, so the edit is a version.
"""

import hashlib
import json
from collections.abc import Collection, Mapping, Sequence
from dataclasses import replace
from typing import Any

from sqlalchemy import Connection, Engine, inspect, select

from starpulse.event_log.store import state_rows
from starpulse.event_log.store.event_store import EventStore, NewEvent, StoredEvent
from starpulse.event_log.store.tables import TASK_MACHINE, machine_active, machine_versions, machines
from starpulse.machine_engine.model.compiled import MachineDefinitionError
from starpulse.machine_engine.model.machine_namespace import definition_of

_A, _V, _M = f'"{machine_active.name}"', f'"{machine_versions.name}"', f'"{machines.name}"'
_JOINED = f'FROM {_A} JOIN {_V} ON {_V}."id" = {_A}."machine_version_id" JOIN {_M} ON {_M}."id" = {_A}."machine_id"'
_ACTIVE_VERSION = f'SELECT {_V}."hash" {_JOINED} WHERE {_M}."name" = :machine'
#: The signal of the Board machine's activations (`EventLog.signal_version`): it moves when another version is active.
BOARD_ACTIVATIONS = _ACTIVE_VERSION.replace(":machine", "'board'")
_ACTIVE_DEFINITIONS = f'SELECT {_M}."name", {_V}."document" {_JOINED} ORDER BY {_M}."name"'
_ACTIVE_VERSIONS = f"""({_M}."name" || ' ' || {_V}."hash", '\n') {_JOINED}"""


def active_versions(db: Connection) -> dict[str, str]:
    """The hash of the version each machine with an active version runs under, read on `db`."""
    folded = db.exec_driver_sql(f"SELECT {state_rows.FOLD[db.dialect.name]}{_ACTIVE_VERSIONS}").scalar()
    return dict(line.rsplit(" ", 1) for line in folded.split("\n")) if folded else {}


def holds_machine_rows(db: Connection) -> bool:
    """Whether `db`'s store has the migration that keys an active version by its machine's row."""
    seen = inspect(db)
    return seen.has_table(machine_active.name) and "machine_id" in {
        column["name"] for column in seen.get_columns(machine_active.name)
    }


def active_documents(db: Connection, names: Collection[str]) -> dict[str, tuple[str, Mapping[str, Any]]]:
    """The hash and document of the version each machine of `names` with an active version runs, in one statement."""
    query = (
        select(machines.c.name, machine_versions.c.hash, machine_versions.c.document)
        .select_from(machine_active)
        .join(machine_versions, machine_versions.c.id == machine_active.c.machine_version_id)
        .join(machines, machines.c.id == machine_active.c.machine_id)
        .where(machines.c.name.in_(names))
    )
    return {row.name: (row.hash, row.document) for row in db.execute(query)}


def active_version(db: Connection, machine: str) -> str | None:
    """The hash of the version `machine` runs under, read on `db`; None before its first activation."""
    return db.exec_driver_sql(_ACTIVE_VERSION, {"machine": machine}).scalar()


#: The payload field of each Event that names a State.
_STATE_FIELD = {"TaskCreated": "state", "TaskImported": "state", "Transitioned": "to"}


class StrandedTasks(MachineDefinitionError):
    """A definition that drops a State live Tasks hold, with no `migrations` mapping for it."""


class StaleBase(MachineDefinitionError):
    """A write named a base version that is no longer the active one of its machine, or none where one is active."""


class MissingMachine(LookupError):
    """No active machine has the name."""


class RefusedRetire(MachineDefinitionError):
    """A machine that cannot go while the store relies on it."""


class MachineRegistry:
    def __init__(self, engine: Engine, store: EventStore) -> None:
        self._engine = engine
        self._store = store

    def active_hash(self, machine: str) -> str | None:
        """The hash of the version `machine`'s commands validate against, None before its first activation."""
        with self._engine.connect() as db:
            return active_version(db, machine)

    def active_definitions(self, names: Collection[str] | None = None) -> dict[str, Mapping[str, Any]]:
        """The definition document each machine with an active version runs, those of `names` alone when they are given:
        a document is parsed only when it is wanted."""
        with self._engine.connect() as db:
            return {
                name: json.loads(document)
                for name, document in db.exec_driver_sql(_ACTIVE_DEFINITIONS)
                if names is None or name in names
            }

    def retired_definitions(self) -> dict[str, tuple[str, Mapping[str, Any], str | None]]:
        """The hash and definition each machine with no active version last ran (its newest where the retire kept none),
        and the reason it was retired for."""
        active = select(machine_active.c.machine_id)
        query = (
            select(machines.c.name, machines.c.archive_reason, machine_versions.c.hash, machine_versions.c.document)
            .join(machine_versions, machine_versions.c.machine_id == machines.c.id)
            .where(machines.c.id.not_in(active))
            # the last row of a name wins: the version it last ran, else (all NULL) its newest
            .order_by(
                machine_versions.c.id == machines.c.last_version_id,
                machine_versions.c.created_on,
                machine_versions.c.id,
            )
        )
        with self._engine.connect() as db:
            return {row.name: (row.hash, row.document, row.archive_reason) for row in db.execute(query)}

    def definition(self, digest: str) -> Mapping[str, Any]:
        """The definition document that has `digest`."""
        with self._engine.connect() as db:
            found = db.execute(select(machine_versions.c.document).where(machine_versions.c.hash == digest)).scalar()
        if found is None:
            raise MachineDefinitionError(f"no definition has hash {digest}")
        return found

    def append(
        self,
        subject_kind: str,
        subject_id: str,
        expected_version: int,
        events: Sequence[NewEvent],
        *,
        machine: str = TASK_MACHINE,
    ) -> list[StoredEvent]:
        """`EventStore.append` of `events` stamped with the hash of `machine`'s active version, each State they name
        checked against it. Raises `MachineDefinitionError` when none is active or an Event names a State it lacks."""
        digest = self.active_hash(machine)
        if digest is None:
            raise MachineDefinitionError(f"{machine}: no definition is active")
        spelled = state_rows.spelled_names(self.definition(digest)["states"])
        for event in events:
            named = event.payload.get(_STATE_FIELD.get(event.type, ""))
            if named is not None and str(named).strip().casefold() not in spelled:
                raise MachineDefinitionError(
                    f"{machine}: {event.type} names State {named}, which version {digest[:12]} lacks"
                )
        return self._store.append(
            subject_kind, subject_id, expected_version, [replace(e, definition_hash=digest) for e in events]
        )


def version_hashes(document: Mapping[str, Any]) -> tuple[str, str]:
    """The hash of the version `document` (no state ids) is kept by, and the one it takes when the definition's digest
    already keeps another document."""
    digest = definition_of(document).digest
    return digest, hashlib.sha256(f"{digest} {json.dumps(document, sort_keys=True)}".encode()).hexdigest()
