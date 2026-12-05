"""The machines: page the declared ones, read one in the structured shape, and write the store's. Each answers its
model and raises the `Refusal` of what it will not do."""

import pickle
from collections.abc import Callable, Mapping
from hashlib import sha256
from typing import Any

from sqlalchemy import Connection

from starpulse.board.adapters import policy_store
from starpulse.board.model.policy_diff import policy_of
from starpulse.contracts.api.dto.errors import Refusal, refusal
from starpulse.contracts.api.dto.machine_definition import MachineRecord, PolicyRows
from starpulse.contracts.api.dto.pages import MachinePage, MachineRow
from starpulse.contracts.api.dto.requests import (
    ArchiveMachineOp,
    CreateMachineOp,
    MachineBatchRequest,
    MachineListRequest,
    PutMachineOp,
)
from starpulse.contracts.api.dto.results import MachineAccepted, MachineRetired, MachinesBatched
from starpulse.event_log.machine_store import MachineStore, MissingMachine, RefusedRetire
from starpulse.event_log.store import StaleVersion
from starpulse.event_log.store.machine_registry import TASK_MACHINE, StaleBase, StrandedTasks, active_versions
from starpulse.event_log.store.state_rows import keyed_ids, rows_of, with_ids
from starpulse.machine_engine.model.machine_definition import MachineDefinitionError
from starpulse.views.application.commands.guard import batched, checked_query
from starpulse.views.model.machine_shape import Documents, document, parents_of, record


def known_machines(documents: Callable[[], Documents] | None, store: MachineStore | None) -> Documents:
    """The declared documents by file stem, each overlaid by the store's version of the name its file declares."""
    files = documents() if documents else {}
    stem = {doc.get("name", key): key for key, doc in files.items()}
    return {
        **files,
        **{stem.get(name, name): doc for name, doc in (store.active_definitions() if store else {}).items()},
    }


def stored_name(name: str, known: Documents) -> str:
    """The name the store keys `name` by: the one its document declares, as `review_fix.yaml` declares `ReviewFix`."""
    return str(known[name].get("name", name)) if name in known else name


def _policy_version(db: Connection, machine: str) -> str | None:
    """The policy version `machine`'s rows are at: only the Board's machine holds rows."""
    return policy_store.version(db) if machine == TASK_MACHINE else None


def _revision(definition: str | None, policy: str | None) -> str | None:
    """The `hash` a record answers and a save names as its `base`: the definition's, or over a stored policy, one of both."""
    return sha256(f"{definition} {policy}".encode()).hexdigest() if definition and policy else definition


def _revising(machine: str) -> Callable[[Connection, str | None], str | None]:
    """`_revision` of a definition hash and the policy rows `db`'s transaction sees for `machine`."""
    return lambda db, definition: _revision(definition, _policy_version(db, machine))


def machines_list(
    query: Mapping[str, list[str]], documents: Callable[[], Documents] | None, store: MachineStore | None
) -> MachinePage:
    """The page of the machines the `query` asks for, by name, each with its `type` and parent links, and how many its
    `name` keeps; 422 for a query the list does not take."""
    asked = checked_query(MachineListRequest, query)
    known = known_machines(documents, store)
    kept = sorted(name for name in known if asked.name in (None, name))
    return MachinePage(
        items=[
            MachineRow(name=name, type=known[name].get("type", "machine"), parents=parents_of(name, known))
            for name in kept[asked.offset : asked.offset + asked.limit]
        ],
        total=len(kept),
    )


def record_inputs(documents: Callable[[], Documents] | None, store: MachineStore | None) -> object:
    """What `machine_record` reads, as a value that stays equal while its answer does, read without loading a definition
    of the store's. The `policies` rows follow from it: the stored policy's version, else the declared documents."""
    # bytes, not the dicts: a record answers in declared order, which dict equality ignores
    files = pickle.dumps(documents() if documents else {})
    return files, (store.read(lambda db: (active_versions(db), keyed_ids(db), policy_store.version(db))) if store else None)


def machine_record(
    name: str,
    documents: Callable[[], Documents] | None,
    policies: Callable[[], Mapping[str, Any]] | None,
    store: MachineStore | None,
) -> MachineRecord:
    """`name`'s definition in the structured shape, the Board's with the governing `policies` rows, and the `hash` of
    what the store runs it under, definition and rows; 404 for a name that is no machine."""
    known = known_machines(documents, store)
    if name not in known:
        raise refusal(404, {"error": f"{name} is not a machine here"})
    stored = stored_name(name, known)
    # Read before the rows: a policy written between the two makes this base stale, never one that covers unseen rows.
    policy = store.read(lambda db: _policy_version(db, stored)) if store else None
    rows = policies() if policies and stored == TASK_MACHINE else {}
    digest = store.active_hash(stored) if store else None
    if store and digest:
        # the version the hash names, not one a write since replaced
        known = {**known, name: with_ids(store.definition(digest), store.read(lambda db: rows_of(db, stored)))}
    return MachineRecord.model_validate(record(name, known, rows) | {"hash": _revision(digest, policy)})


def _held(store: MachineStore | None) -> MachineStore:
    """The store a write needs; 503 where the server keeps none."""
    if store is None:
        raise refusal(503, {"error": "this server keeps no machine store"})
    return store


def _refusal(error: Exception) -> Refusal:
    """The refusal of a machine write: 409 for a change the store's state refuses, 404 for a machine it lacks, 422 for a definition that does not compile."""
    if isinstance(error, MissingMachine):
        return refusal(404, {"error": f"{error} is not a machine here"})
    if isinstance(error, StrandedTasks | StaleBase | RefusedRetire | StaleVersion):
        return refusal(409, {"error": str(error)})
    return refusal(422, {"error": str(error)})


def _written(
    request: MachineRecord, known: Documents, replaces: str | None = None
) -> tuple[dict[str, Any], Callable[[Any], None] | None]:
    if request.policies and request.name != TASK_MACHINE:
        raise ValueError(f"only the {TASK_MACHINE} machine holds policy rows")
    doc = document(request, known, replaces)
    if not request.policies:
        return doc, None
    policy = policy_of(PolicyRows.model_validate(request.policies).model_dump())
    return doc, lambda db: policy_store.write(db, policy)


def create_machine(
    request: MachineRecord, documents: Callable[[], Documents] | None, store: MachineStore | None
) -> MachineAccepted:
    """Add the machine `request` holds to the store, with its policy rows, and answer its `hash`; 409 when the store has
    an active machine of the name, 422 for a definition or rows that do not validate."""
    store = _held(store)
    try:
        doc, within = _written(request, known_machines(documents, store))
        revision = store.create(doc, within, _revising(doc["name"]))
    except (MachineDefinitionError, StaleVersion, ValueError) as error:
        raise _refusal(error) from error
    return MachineAccepted(accepted=True, hash=revision)


def put_machine(
    request: MachineRecord, name: str, documents: Callable[[], Documents] | None, store: MachineStore | None
) -> MachineAccepted:
    """Make the machine `request` holds the version of `name` that follows `base`, with its policy rows written in the
    same transaction, and answer the new `hash`; 404 for a machine the store lacks, 409 for a stale `base` (the Board's
    also once its policy rows changed) or a change that strands a live task, 422 for a definition or rows that do not validate."""
    store = _held(store)
    try:
        known = known_machines(documents, store)
        doc, within = _written(request, known, name)
        stored = stored_name(name, known)
        doc |= {"name": stored_name(request.name, known)}
        revision = store.put(stored, doc, request.base, within, _revising(stored))
    except (MachineDefinitionError, MissingMachine, StaleVersion, ValueError) as error:
        raise _refusal(error) from error
    return MachineAccepted(accepted=True, hash=revision)


def delete_machine(name: str, store: MachineStore | None) -> MachineRetired:
    """Retire `name`, keeping every version; 404 for a machine with no active version, 409 for the Board's machine or
    one an active machine lists as a submachine."""
    store = _held(store)
    try:
        store.retire(name)
    except (MachineDefinitionError, MissingMachine) as error:
        raise _refusal(error) from error
    return MachineRetired(machine=name)


def batch_machines(
    request: MachineBatchRequest, documents: Callable[[], Documents] | None, store: MachineStore | None
) -> MachinesBatched:
    """Apply each op as its single route would, in order, each in its own transaction: a refused op answers its refusal
    and leaves the others applied. 503 for the whole batch where the server keeps no store."""
    store = _held(store)

    def applied(op: CreateMachineOp | PutMachineOp | ArchiveMachineOp) -> MachineAccepted | MachineRetired:
        match op:
            case CreateMachineOp():
                return create_machine(op.body, documents, store)
            case PutMachineOp():
                return put_machine(op.body, op.name, documents, store)
            case ArchiveMachineOp():
                return delete_machine(op.name, store)

    return MachinesBatched(results=batched(request.ops, applied))
