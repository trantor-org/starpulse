"""The machines: page the declared ones, read one in the structured shape, and write the store's. Each answers its
model and raises the `Refusal` of what it will not do."""

from collections.abc import Callable, Collection, Mapping, Sequence

from starpulse.board.model.board_feed import BoardFeed
from starpulse.contracts.api.dto.errors import (
    InvalidMachine,
    MachineRefused,
    NoMachineStore,
    NotHere,
    Refusal,
    StaleEdit,
)
from starpulse.contracts.api.dto.errors import RoleInUse as RoleInUseRefusal
from starpulse.contracts.api.dto.machine_definition import MachineRecord
from starpulse.contracts.api.dto.pages import MachinePage
from starpulse.contracts.api.dto.requests import (
    ArchiveMachineOp,
    CreateMachineOp,
    MachineBatchRequest,
    MachineListRequest,
    PutMachineOp,
)
from starpulse.contracts.api.dto.results import MachineAccepted, MachineRetired, MachinesBatched
from starpulse.contracts.api.dto.v1_records import KeyedItemV1, KeyedListV1, KeyedListWriteV1, MachinePatchV1
from starpulse.event_log.machine_store import MachineStore, MissingMachine, RefusedRetire, RoleInUse
from starpulse.event_log.store.machine_registry import StaleBase, StrandedTasks, active_documents, active_versions
from starpulse.event_log.store.state_rows import keyed_ids, rows_of_machines, with_ids
from starpulse.machine_engine.model.compiled import MachineDefinitionError
from starpulse.views.application.commands.guard import batched, checked, checked_query
from starpulse.views.model.board_layout import board_layout
from starpulse.views.model.machine_shape import BOARD, Documents, document, held_machines, machine_row, record
from starpulse.views.model.phase_layout import progress_layout
from starpulse.views.model.review_layout import review_level
from starpulse.views.model.sun_layout import skill_levels, steps_level


def known_machines(
    documents: Callable[[], Documents] | None, store: MachineStore | None, names: Collection[str] | None = None
) -> Documents:
    """The declared documents by file stem, each overlaid by the store's version of the machine of that name; with
    `names`, the store's versions of those machines alone."""
    return {**(documents() if documents else {}), **(store.active_definitions(names) if store else {})}


def _stored(store: MachineStore | None) -> Documents:
    return dict(store.active_definitions()) if store else {}


def machines_list(
    query: Mapping[str, list[str]],
    store: MachineStore | None,
    served: Collection[str] = (),
    documents: Callable[[], Documents] | None = None,
) -> MachinePage:
    """The page of the machines the `query` asks for, by name: the store's active ones and the `served` ones it holds none
    of (`ci`, the session table), read from `documents`. Each has its `type` and parent links, beside how many its `name`
    keeps; 422 for a query the list does not take."""
    asked = checked_query(MachineListRequest, query)
    held = held_machines(_stored(store), served, documents)
    kept = sorted(name for name in held if asked.name in (None, name))
    return MachinePage(
        items=[machine_row(name, held[name]) for name in kept[asked.offset : asked.offset + asked.limit]],
        total=len(kept),
    )


def record_inputs(store: MachineStore | None) -> object:
    """What `machine_record` reads, as a value that stays equal while its answer does, read without loading a definition
    of the store's."""
    return store.read(lambda db: (active_versions(db), keyed_ids(db))) if store else None


def machine_record(
    name: str,
    store: MachineStore | None,
    feed: BoardFeed | None = None,
    documents: Callable[[], Documents] | None = None,
) -> MachineRecord:
    """`name`'s definition in the structured shape and the `hash` of what the store runs it under. A machine `feed`
    draws that the store holds none of (`ci`, the session table) is read from `documents`, with no `hash`; 404 for any
    other name. When `feed` draws it, its `geometry` holds its steps as suns. The Board's and the phase
    machine's also hold what is worked out from the machines `feed` draws: the Board's laid out for its open lanes with
    its Review level, the phase machine's level and each phase's skills as suns. The steps and skills are on this read
    alone, not on a list's."""
    known = _stored(store)
    if name not in known:
        drawn_from_code = documents and feed and name in feed.machines
        known = documents() if drawn_from_code else {}
        if name not in known:
            raise NotHere(noun="machine", ref=name).refused()
    return machine_records([name], {name: known}, store, feed, detail=True)[0]


def machine_records(
    names: Sequence[str],
    known: Mapping[str, Documents],
    store: MachineStore | None,
    feed: BoardFeed | None,
    *,
    detail: bool = False,
) -> list[MachineRecord]:
    """`machine_record` of each of `names`, `known` holding the definitions each is read beside, the store's versions
    and state ids read once for all of them. Without `detail`, the records a list holds: no suns for steps or skills,
    which would slow the page's first read."""
    active, rows = (
        store.read(lambda db: (active_documents(db, names), rows_of_machines(db, names))) if store else ({}, {})
    )
    found = []
    for name in names:
        digest, beside = None, known[name]
        if name in active:
            # the version the hash names, not one a write since replaced
            digest, document = active[name]
            beside = {**beside, name: with_ids(document, rows.get(name, []))}
        found.append(_recorded(name, beside, digest, feed, detail))
    return found


def _recorded(name: str, known: Documents, digest: str | None, feed: BoardFeed | None, detail: bool) -> MachineRecord:
    geometry = _levels(name, feed) | (_detail(name, feed) if detail else {})
    return MachineRecord.model_validate(record(name, known) | {"hash": digest, "etag": digest, "geometry": geometry})


def _levels(name: str, feed: BoardFeed | None) -> dict[str, object]:
    if feed is None:
        return {}
    if name == BOARD:
        review = review_level(feed.machines[BOARD], feed.roles.review, feed.roles.working)
        return {"levels": board_layout(feed.machines, feed.roles.wire().get("lanes")), "review": review}
    if name == feed.phase_machine:
        return {"levels": progress_layout(feed.machines, feed.roles.wire(), name)}
    return {}


def _detail(name: str, feed: BoardFeed | None) -> dict[str, object]:
    if feed is None or name not in feed.machines:
        return {}
    detail: dict[str, object] = {"steps": steps_level(name, feed.machines[name]).layout()}
    if name == feed.phase_machine:
        detail["skills"] = {phase: level.layout() for phase, level in skill_levels(feed.machines, name).items()}
    return detail


def _held(store: MachineStore | None) -> MachineStore:
    """The store a write needs; 503 where the server keeps none."""
    if store is None:
        raise NoMachineStore().refused()
    return store


def _refusal(error: Exception) -> Refusal:
    """The refusal of a machine write: 409 for a change the store's state refuses, 404 for a machine it lacks, 422 for a definition that does not compile."""
    if isinstance(error, MissingMachine):
        return NotHere(noun="machine", ref=str(error)).refused()
    if isinstance(error, StrandedTasks | StaleBase | RefusedRetire):
        return MachineRefused(error=str(error)).refused()
    return InvalidMachine(error=str(error)).refused()


def create_machine(
    request: MachineRecord, documents: Callable[[], Documents] | None, store: MachineStore | None
) -> MachineAccepted:
    """Add the machine `request` holds to the store, with its policy rows, and answer its `hash`; 409 when the store has
    an active machine of the name, 422 for a definition or rows that do not validate."""
    store = _held(store)
    try:
        doc = document(request, known_machines(documents, store))
        revision = store.create(doc)
    except (MachineDefinitionError, ValueError) as error:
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
        doc = document(request, known, name)
        doc |= {"name": request.name}
        revision = store.put(name, doc, request.base)
    except (MachineDefinitionError, MissingMachine, ValueError) as error:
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


def read_roles(store: MachineStore | None) -> KeyedListV1:
    """The owner's role list, which machine states name, and its version; 503 where the server keeps no store."""
    items, version = _held(store).roles()
    return KeyedListV1(items=[KeyedItemV1(**item) for item in items], version=version)


def apply_roles(request: KeyedListWriteV1, store: MachineStore | None) -> KeyedListV1:
    """Make the list `request` holds the role list and answer it; 409 when it drops a role a live state or an open task
    names."""
    try:
        _held(store).put_roles([item.model_dump() for item in request.items])
    except RoleInUse as error:
        raise RoleInUseRefusal(error=str(error)).refused() from error
    return read_roles(store)


def edit_machine(
    edit: MachinePatchV1, name: str, documents: Callable[[], Documents] | None, store: MachineStore | None
) -> None:
    """Write the fields `edit` names over the version its `etag` names, as `put_machine` writes a whole record; 409 for
    an `etag` that is not the active version's, 422 for a change that leaves an invalid machine."""
    store = _held(store)
    active = store.read(lambda db: active_documents(db, [name]))
    if name not in active:
        raise NotHere(noun="machine", ref=name).refused()
    digest, stored = active[name]
    if edit.etag != digest:
        raise StaleEdit(ident=name, stale=["etag"], current={}).refused()
    current = record(name, {**known_machines(documents, store), name: stored})
    given = edit.model_dump(mode="json", by_alias=True, exclude_unset=True, exclude={"etag"})
    merged = checked(MachineRecord, lambda: MachineRecord.model_validate(current | given | {"base": digest}))
    put_machine(merged, name, documents, store)


def restore_machine(name: str, store: MachineStore | None) -> None:
    """Make the last version of the archived machine `name` active again; 404 for a name never stored, 409 for one that
    is not archived, 422 for a version that no longer compiles."""
    store = _held(store)
    if (found := store.retired_definitions().get(name)) is None:
        if store.active_hash(name) is None:
            raise NotHere(noun="machine", ref=name).refused()
        raise MachineRefused(error=f"{name} is not archived").refused()
    try:
        store.create(found[1])
    except (MachineDefinitionError, ValueError) as error:
        raise _refusal(error) from error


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
