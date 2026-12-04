"""The machines: page the declared ones, read one in the structured shape, and write the store's."""

from collections.abc import Callable, Mapping
from hashlib import sha256
from typing import Any

from sqlalchemy import Connection

from starpulse.board.adapters import policy_store
from starpulse.board.model.policy_diff import policy_of
from starpulse.contracts.api.dto.machine_definition import MachineRecord, PolicyRows
from starpulse.contracts.api.dto.requests import MachineListRequest
from starpulse.event_log.machine_store import MachineStore, MissingMachine, RefusedRetire
from starpulse.event_log.store import StaleVersion
from starpulse.event_log.store.machine_registry import TASK_MACHINE, StaleBase, StrandedTasks
from starpulse.machine_engine.model.machine_definition import MachineDefinitionError
from starpulse.views.application.commands.guard import may_write, source_refusal, with_request
from starpulse.views.model.machine_shape import Documents, document, parents_of, record

_NO_STORE = (503, {"error": "this server keeps no machine store"})


def _known(documents: Callable[[], Documents] | None, store: MachineStore | None) -> Documents:
    """The declared documents by file stem, each overlaid by the store's version of the name its file declares."""
    files = documents() if documents else {}
    stem = {doc.get("name", key): key for key, doc in files.items()}
    return {**files, **{stem.get(name, name): doc for name, doc in (store.active_definitions() if store else {}).items()}}


def _stored(name: str, known: Documents) -> str:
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


@with_request(MachineListRequest, "Listing machines")
def machines_list(
    request: MachineListRequest, documents: Callable[[], Documents] | None, store: MachineStore | None
) -> tuple[int, dict[str, Any]]:
    """The page of the machines `request` asks for, by name, each with its `type` and parent links, and how many the
    filter keeps: the HTTP status and JSON body."""
    known = _known(documents, store)
    kept = sorted(name for name in known if request.filter.name in (None, name))
    return 200, {
        "items": [
            {"name": name, "type": known[name].get("type", "machine"), "parents": parents_of(name, known)}
            for name in kept[request.offset : request.offset + request.limit]
        ],
        "total": len(kept),
    }


def machine_record(
    name: str,
    documents: Callable[[], Documents] | None,
    policies: Callable[[], Mapping[str, Any]] | None,
    store: MachineStore | None,
) -> tuple[int, dict[str, Any]]:
    """`name`'s definition in the structured shape, the Board's with the governing `policies` rows, and the `hash` of
    what the store runs it under, definition and rows: the HTTP status and JSON body."""
    known = _known(documents, store)
    if name not in known:
        return 404, {"error": f"{name} is not a machine here"}
    stored = _stored(name, known)
    # Read before the rows: a policy written between the two makes this base stale, never one that covers unseen rows.
    policy = store.read(lambda db: _policy_version(db, stored)) if store else None
    rows = policies() if policies and stored == TASK_MACHINE else {}
    digest = store.active_hash(stored) if store else None
    if store and digest:
        known = {**known, name: store.definition(digest)}  # the version the hash names, not one a write since replaced
    return 200, record(name, known, rows) | {"hash": _revision(digest, policy)}


def _refusal(error: Exception) -> tuple[int, dict[str, str]]:
    """The status a refused machine write answers: 409 for a change the store's state refuses, 404 for a machine it lacks, 422 for a definition that does not compile."""
    if isinstance(error, MissingMachine):
        return 404, {"error": f"{error} is not a machine here"}
    if isinstance(error, StrandedTasks | StaleBase | RefusedRetire | StaleVersion):
        return 409, {"error": str(error)}
    return 422, {"error": str(error)}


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


@with_request(MachineRecord, "Creating a machine")
def create_machine(
    request: MachineRecord, documents: Callable[[], Documents] | None, store: MachineStore | None
) -> tuple[int, dict[str, Any]]:
    """Add the machine `request` holds to the store, with its policy rows: 201 with its `hash`, 409 when the store has
    an active machine of the name, 422 for a definition or rows that do not validate."""
    if store is None:
        return _NO_STORE
    try:
        doc, within = _written(request, _known(documents, store))
        revision = store.create(doc, within, _revising(doc["name"]))
    except (MachineDefinitionError, StaleVersion, ValueError) as error:
        return _refusal(error)
    return 201, {"accepted": True, "hash": revision}


@with_request(MachineRecord, "Changing a machine")
def put_machine(
    request: MachineRecord, name: str, documents: Callable[[], Documents] | None, store: MachineStore | None
) -> tuple[int, dict[str, Any]]:
    """Make the machine `request` holds the version of `name` that follows `base`, with its policy rows written in the
    same transaction: 200 with the new `hash`, 404 for a machine the store lacks, 409 for a stale `base` (the Board's
    also once its policy rows changed) or a change that strands a live task, 422 for a definition or rows that do not validate."""
    if store is None:
        return _NO_STORE
    try:
        known = _known(documents, store)
        doc, within = _written(request, known, name)
        stored = _stored(name, known)
        doc |= {"name": _stored(request.name, known)}
        revision = store.put(stored, doc, request.base, within, _revising(stored))
    except (MachineDefinitionError, MissingMachine, StaleVersion, ValueError) as error:
        return _refusal(error)
    return 200, {"accepted": True, "hash": revision}


def delete_machine(source: str, name: str, store: MachineStore | None) -> tuple[int, dict[str, Any]]:
    """Retire `name`, keeping every version: 200 with `machine`, 404 for a machine with no active version, 409 for the
    Board's machine or one an active machine lists as a submachine."""
    if not may_write(source):
        return source_refusal("Retiring a machine", source)
    if store is None:
        return _NO_STORE
    try:
        store.retire(name)
    except (MachineDefinitionError, MissingMachine) as error:
        return _refusal(error)
    return 200, {"machine": name}
