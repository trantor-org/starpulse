"""The machine registry: every compiled definition kept by its hash, one active per machine.

A command is validated against the active version and its Event records that version's hash, so a replay reads each
Event under the definition that wrote it. A change that drops a State holding live Tasks is accepted only with a
`migrations` mapping, and then every affected Task gets a `Remapped` Event in the same transaction that activates the
new version: one stale Task rolls the whole change back. That transaction also raises one `machine-definition` `ACTIVATED`
entry on `machine:events`, which the NATS bridge publishes, so a reader that caches a definition drops it on the event.

A version's hash is its definition's digest, which ignores much of a document, a State's label among it. A document
that differs from the one kept under that digest gets a hash of the digest and itself, so the edit is a version.
"""

import hashlib
import json
import time
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from sqlalchemy import Connection, Engine, delete, insert, select, update
from sqlalchemy.exc import IntegrityError

from starpulse.contracts.stamps import utc
from starpulse.contracts.writer import writer
from starpulse.event_log import changes, events, machine_refs
from starpulse.event_log.held import forget
from starpulse.event_log.store import state_rows
from starpulse.event_log.store.event_store import EventStore, NewEvent, StaleVersion, StoredEvent
from starpulse.event_log.store.tables import TASK_MACHINE, machine_active, machine_versions, machines
from starpulse.machine_engine.adapters.machine_files import validate
from starpulse.machine_engine.model.compiled import MachineDefinitionError, compile_document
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


_ANY = object()


@dataclass(frozen=True)
class LiveTask:
    """A Task the change must carry across: its id, the key of the State it holds (the label it shows when the machine
    has no State of that name any more, `label`) and the stream head the caller read it at. An archived Task keeps the
    definition version it was archived under, so activation neither checks nor remaps it."""

    id: str
    state: str
    version: int
    archived: bool = False
    label: str = ""


class MachineRegistry:
    def __init__(self, engine: Engine, store: EventStore) -> None:
        self._engine = engine
        self._store = store

    def activate(
        self,
        document: Mapping[str, Any],
        live: Sequence[LiveTask],
        *,
        base: str | None | object = _ANY,
        within: Callable[[Connection], None] | None = None,
        revision: Callable[[Connection, str | None], str | None] | None = None,
    ) -> str:
        """Make `document` the active version of its machine and return its hash; a document that is already active
        changes only the state ids it carries. `base` is the hash the caller read as active (None for no active version): another one raises
        `StaleBase`. `revision` makes of that hash what `base` is compared with, read under the write lock the transaction
        then keeps; the return is then what it makes of the new hash after `within`. `within` runs in the activating
        transaction, so what it writes lands with the version or not at all.
        Raises `StrandedTasks` naming the States and Tasks a missing mapping strands, and `StaleVersion` when a live
        Task moved since it was read; each leaves the active version as it was."""
        validate(document)
        name = document["name"]
        compile_document(dict(document), Path(name))
        live = [task for task in live if not task.archived]
        mapping = state_mapping(document, live)
        with self._engine.begin() as db:
            if revision is not None:  # a write that changes nothing: SQLite locks out every writer from here to commit
                own = machine_active.c.machine_id == machine_refs.id_of(name)
                db.execute(update(machine_active).where(own).values(machine_id=machine_active.c.machine_id))
            held = self._active(db, name)
            stored = state_rows.without_ids(document)
            digest = self._version_hash(db, stored)
            of_machine = machine_versions.c.machine_id == machine_refs.id_of(name)
            first = db.execute(select(machine_versions.c.id).where(of_machine).limit(1)).first() is None
            by = writer()
            if base is not _ANY:
                found = held if revision is None else revision(db, held)
                if found != base:
                    raise StaleBase(f"{name}: the active version is {found}, not the base {base}")
            if held == digest:
                state_rows.index(db, name, document["states"], state_rows.carried_ids(document))
                if by:  # an import of the version already active changes nothing, so it credits no one anew
                    self._owned(db, name, updated_by=by)
                if within is not None:
                    within(db)
                return digest if revision is None else str(revision(db, digest))
            check_mapping(name, mapping, document["states"], live)
            _check_parents(name, document, self._documents(db))
            self._record(db, name, digest, stored, held)
            state_rows.index(db, name, document["states"], state_rows.carried_ids(document))
            self._owned(db, name, updated_by=by, **({"created_by": by} if first else {}))
            for task in live:
                state = task.state
                if state in mapping and mapping[state] != state:
                    target = document["states"][mapping[state]] or {}
                    remap = NewEvent(
                        "Remapped",
                        {"mapping": {task.label or task.state: target.get("label", mapping[state])}},
                        "starpulse",
                        "registry",
                        definition_hash=digest,
                    )
                    self._store.append("task", task.id, task.version, [remap], connection=db)
                elif self._store.head_in(db, "task", task.id) != task.version:
                    raise StaleVersion(f"{task.id}: its stream moved after it was read at version {task.version}")
            fields = events.fields_of(
                events.DEFINITIONS, events.ACTIVATED, actor="starpulse", run=name, data={"hash": digest}
            )
            changes.raise_change(db, events.STREAM, fields)
            if within is not None:
                within(db)
            return digest if revision is None else str(revision(db, digest))

    def active_hash(self, machine: str) -> str | None:
        """The hash of the version `machine`'s commands validate against, None before its first activation."""
        with self._engine.connect() as db:
            return self._active(db, machine)

    def active_definitions(self, names: Collection[str] | None = None) -> dict[str, Mapping[str, Any]]:
        """The definition document each machine with an active version runs, those of `names` alone when they are given:
        a document is parsed only when it is wanted."""
        with self._engine.connect() as db:
            return {
                name: json.loads(document)
                for name, document in db.exec_driver_sql(_ACTIVE_DEFINITIONS)
                if names is None or name in names
            }

    def retired_definitions(self) -> dict[str, tuple[str, Mapping[str, Any]]]:
        """The hash and definition each machine with no active version last ran; its newest where the retire kept none."""
        active = select(machine_active.c.machine_id)
        query = (
            select(machines.c.name, machine_versions.c.hash, machine_versions.c.document)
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
            return {row.name: (row.hash, row.document) for row in db.execute(query)}

    def retire(self, machine: str) -> None:
        """Drop `machine`'s active version, keeping every version. Raises `MissingMachine` for a name with none, and
        `RefusedRetire` for the Board's machine or one an active machine lists as a submachine."""
        if machine == TASK_MACHINE:
            raise RefusedRetire(f"{machine}: the machine that moves Tasks cannot be retired")
        with self._engine.begin() as db:
            if self._active(db, machine) is None:
                raise MissingMachine(machine)
            parents = [name for name, document in self._documents(db).items() if machine in _submachines(document)]
            if parents:
                raise RefusedRetire(f"{machine}: still a submachine of {', '.join(sorted(parents))}")
            forget(db)
            own = machine_active.c.machine_id == machine_refs.id_of(machine)
            ran = select(machine_active.c.machine_version_id).where(own).scalar_subquery()
            self._owned(db, machine, updated_by=writer(), last_version_id=ran)
            db.execute(delete(machine_active).where(own))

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

    @staticmethod
    def _documents(db: Connection) -> dict[str, Mapping[str, Any]]:
        rows = db.execute(
            select(machines.c.name, machine_versions.c.document)
            .select_from(machine_active)
            .join(machine_versions, machine_versions.c.id == machine_active.c.machine_version_id)
            .join(machines, machines.c.id == machine_active.c.machine_id)
        )
        return {name: document for name, document in rows}

    @staticmethod
    def _owned(db: Connection, machine: str, **named: Any) -> None:
        db.execute(update(machines).where(machines.c.name == machine).values(named))

    @staticmethod
    def _active(db: Connection, machine: str) -> str | None:
        return active_version(db, machine)

    @staticmethod
    def _version_hash(db: Connection, document: Mapping[str, Any]) -> str:
        digest, alternate = version_hashes(document)
        kept = db.execute(select(machine_versions.c.document).where(machine_versions.c.hash == digest)).scalar()
        return digest if kept is None or kept == document else alternate

    @staticmethod
    def _record(db: Connection, machine: str, digest: str, document: Mapping[str, Any], held: str | None) -> None:
        """Make `digest` active in place of `held`, the version the caller read: a write that finds another active raises
        `StaleBase`. It writes before the caller's checks, so a SQLite store holds its write lock for what they read."""
        forget(db)
        now = utc(time.time())
        mid = machine_refs.machine_id(db, machine)
        version = db.execute(select(machine_versions.c.id).where(machine_versions.c.hash == digest)).scalar()
        if version is None:
            added = insert(machine_versions).values(
                hash=digest, machine_id=mid, document=dict(document), created_on=now
            )
            version = db.execute(added.returning(machine_versions.c.id)).scalar_one()
        try:
            if held is None:
                db.execute(insert(machine_active).values(machine_id=mid, machine_version_id=version, activated_on=now))
                return
            read = select(machine_versions.c.id).where(machine_versions.c.hash == held).scalar_subquery()
            moved = db.execute(
                update(machine_active)
                .where(machine_active.c.machine_id == mid, machine_active.c.machine_version_id == read)
                .values(machine_version_id=version, activated_on=now)
            )
        except IntegrityError as error:
            raise StaleBase(f"{machine}: another version became active after {held} was read") from error
        if moved.rowcount != 1:
            raise StaleBase(f"{machine}: the active version is no longer {held}")


def version_hashes(document: Mapping[str, Any]) -> tuple[str, str]:
    """The hash of the version `document` (no state ids) is kept by, and the one it takes when the definition's digest
    already keeps another document."""
    digest = definition_of(document).digest
    return digest, hashlib.sha256(f"{digest} {json.dumps(document, sort_keys=True)}".encode()).hexdigest()


def _submachines(document: Mapping[str, Any]) -> set[str]:
    return {link.get("machine") for link in document.get("submachines", ())}


def _check_parents(machine: str, document: Mapping[str, Any], active: Mapping[str, Mapping[str, Any]]) -> None:
    """Refuse a document whose `parents` disagree with the active machines whose `submachines` name it. A declared parent
    with no active version yet is not held against it, so a first install may import a child before its parent."""
    declared = set(document.get("parents", ()))
    linked = {name for name, other in active.items() if name != machine and machine in _submachines(other)}
    absent = {name for name in active if name != machine and name in declared} - linked
    unnamed = {name for name in linked if name not in declared}
    if absent or unnamed:
        raise MachineDefinitionError(
            f"{machine}: parents {sorted(document.get('parents', ()))} disagree with the active machines whose submachines name it {sorted(linked)}"
        )


def state_mapping(document: Mapping[str, Any], live: Sequence[LiveTask]) -> dict[str, str]:
    """Where each State a version of `document` drops goes: its declared `migrations`, and a held label it declares."""
    # A Task in a lane the active version lacks holds its label, so a version declaring that lane takes it back.
    states = document["states"]
    names = state_rows.spelled_names(states)
    held = {t.state: names[t.state.casefold()] for t in live if t.state not in states and t.state.casefold() in names}
    return held | document.get("migrations", {})


def check_mapping(
    machine: str, mapping: Mapping[str, str], states: Mapping[str, Any], live: Sequence[LiveTask]
) -> None:
    """Refuse a mapping into a State the version lacks, then each dropped State a live Task holds that the mapping omits."""
    missing = [f"{old} -> {new}" for old, new in mapping.items() if new not in states]
    if missing:
        raise MachineDefinitionError(f"{machine}: migrations name States the version lacks: {', '.join(missing)}")
    stranded: dict[str, list[str]] = {}
    for task in live:
        if task.state not in states and task.state not in mapping:
            stranded.setdefault(task.state, []).append(task.id)
    if stranded:
        held = "; ".join(f"{state} ({', '.join(ids)})" for state, ids in stranded.items())
        raise StrandedTasks(f"{machine}: States dropped with live Tasks and no migrations mapping: {held}")
