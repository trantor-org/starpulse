"""The rows that give each stored machine and each of its states an id that outlives a re-key.

A write carries a state's id as `uuid` beside its key. The rows are the one authority for ids: a stored version, kept by
a hash that ignores them, never holds one.
"""

import uuid
from collections.abc import Callable, Mapping
from typing import Any, NamedTuple

from sqlalchemy import Connection, delete, insert, select

from starpulse.event_log.store.tables import machine_active, machine_states, machine_versions, machines
from starpulse.machine_engine.model.board_lanes import lane_id
from starpulse.machine_engine.model.machine_definition import MachineDefinitionError, declared_role


class StateRow(NamedTuple):
    id: str
    machine_id: str
    key: str
    role: str | None


def carried_ids(document: Mapping[str, Any]) -> dict[str, str]:
    """The id each state of `document` that names one carries."""
    return {key: body["uuid"] for key, body in document["states"].items() if body and "uuid" in body}


def without_ids(document: Mapping[str, Any]) -> dict[str, Any]:
    states = {
        key: body and {name: value for name, value in body.items() if name != "uuid"}
        for key, body in document["states"].items()
    }
    return {**document, "states": states}


def with_ids(document: Mapping[str, Any], rows: list[StateRow]) -> dict[str, Any]:
    """`document` with each state that has a row carrying its id."""
    ids = {row.key: {"uuid": row.id} for row in rows}
    return {
        **document,
        "states": {key: {**(body or {}), **ids.get(key, {})} for key, body in document["states"].items()},
    }


def index(db: Connection, machine: str, states: Mapping[str, Any], carried: Mapping[str, str]) -> None:
    """Make `states` the rows of `machine`, on `db`. A state takes the id it carries, else the one its key held, else a
    new one. Raises `MachineDefinitionError` for an id two states carry or another machine's state holds."""
    held = db.execute(select(machines.c.id).where(machines.c.name == machine)).scalar()
    if held is None:
        held = str(uuid.uuid7())
        db.execute(insert(machines).values(id=held, name=machine))
    own = machine_states.c.machine_id == held
    claimed = set(carried.values())
    taken = select(machine_states.c.id).where(machine_states.c.id.in_(claimed), ~own)
    if len(claimed) != len(carried) or db.execute(taken).first() is not None:
        raise MachineDefinitionError(f"{machine}: each state's uuid must be its own, held by no other state")
    held_ids = db.execute(select(machine_states.c.key, machine_states.c.id).where(own))
    kept = {key: state for key, state in held_ids if state not in claimed}
    rows = []
    for key, body in states.items():
        found = carried.get(key) or kept.get(key)
        role = declared_role(body or {})
        rows.append({"id": found or str(uuid.uuid7()), "machine_id": held, "key": key, "role": role})
    db.execute(delete(machine_states).where(own))
    db.execute(insert(machine_states), rows)


def rows_of(db: Connection, machine: str) -> list[StateRow]:
    """`machine`'s state rows, by key."""
    found = db.execute(
        select(machine_states.c.id, machine_states.c.machine_id, machine_states.c.key, machine_states.c.role)
        .join(machines, machines.c.id == machine_states.c.machine_id)
        .where(machines.c.name == machine)
        .order_by(machine_states.c.key)
    )
    return [StateRow(*row) for row in found]


def keyed_ids(db: Connection) -> list[tuple[str, str]]:
    """Every state row's id and key: what a record answered with ids is stale against."""
    found = db.execute(select(machine_states.c.id, machine_states.c.key).order_by(machine_states.c.id))
    return [(row.id, row.key) for row in found]


class StateIndex:
    """The ids of one machine's states, loaded on the first resolve: what the fold stores a Task's state as.

    `load` answers each state's id by key and the key each alias names. An Event written with the state's key resolves by
    it; one stored with a label resolves through the legacy mapping, which only the fold reads: the label as `lane_id`
    spells a key, or an alias as written or so spelled."""

    def __init__(self, load: Callable[[], tuple[Mapping[str, str], Mapping[str, str]]]) -> None:
        self._load = load
        self._ids: Mapping[str, str] | None = None
        self._names: dict[str, str] = {}

    def resolve(self, key: str | None, label: str) -> str | None:
        """The id of the state `key` names, else of the one `label` spells (a writer derives `key` from the label, so an
        alias spells none); None for a state the machine lacks."""
        if self._ids is None:
            self._ids, aliases = self._load()
            spelled = {lane_id(alias): target for alias, target in aliases.items()}
            self._names = {**spelled, **aliases, **{state: state for state in self._ids}}
        if key and (found := self._ids.get(key)):
            return found
        return self._ids.get(self._names.get(label) or self._names.get(lane_id(label)) or "")


def state_index(db: Connection, machine: str) -> StateIndex:
    """The `StateIndex` of `machine`'s active version, read on `db` when first asked."""

    def load() -> tuple[dict[str, str], dict[str, str]]:
        ids = {row.key: row.id for row in rows_of(db, machine)}
        document = db.execute(
            select(machine_versions.c.document)
            .join(machine_active, machine_active.c.machine_version_id == machine_versions.c.id)
            .where(machine_active.c.machine == machine)
        ).scalar()
        states = (document or {}).get("states", {})
        return ids, {alias: key for key, body in states.items() for alias in (body or {}).get("aliases", ())}

    return StateIndex(load)
