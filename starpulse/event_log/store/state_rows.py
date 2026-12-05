"""The rows that give each stored machine and each of its states an id that outlives a re-key.

A write carries a state's id as `uuid` beside its key. The rows are the one authority for ids: a stored version, kept by
a hash that ignores them, never holds one.
"""

import uuid
from collections.abc import Mapping
from typing import Any, NamedTuple

from sqlalchemy import Connection, delete, insert, select

from starpulse.event_log.store.tables import machine_states, machines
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
