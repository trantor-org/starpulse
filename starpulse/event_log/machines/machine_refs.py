"""How a row names a machine, one of its states or one of its versions: by the id of the row of `machines`,
`machine_states` or `machine_versions`, never by the name, key or hash. A writer resolves the ids with `ids`; a reader
that wants the words builds them in SQL with `name_of`, `key_of` and `hash_of`."""

import uuid
from collections.abc import Collection, Iterable
from typing import NamedTuple

from sqlalchemy import ColumnElement, Connection, Select, bindparam, select
from sqlalchemy.dialects import sqlite

from starpulse.event_log.machines.held import forget
from starpulse.event_log.schema.tables import machine_active, machine_states, machine_versions, machines


class UndeclaredState(ValueError):
    """A write named a state its machine has not declared in any version it activated."""


class Refs(NamedTuple):
    """The ids a row names its machine, state and version by; the last two are None for a row that names none."""

    machine_id: str
    state_id: str | None
    machine_version_id: str | None


def machine_id(db: Connection, name: str) -> str:
    """The id of the machine `name`, a row made for a machine no version has been activated for yet."""
    found = db.execute(select(machines.c.id).where(machines.c.name == name)).scalar()
    if found is not None:
        return found
    minted = str(uuid.uuid7())
    db.execute(sqlite.insert(machines).values(id=minted, name=name).on_conflict_do_nothing())
    return db.execute(select(machines.c.id).where(machines.c.name == name)).scalar_one()


def declare(db: Connection, machine: str, states: Iterable[str]) -> None:
    """Register `machine` and each of `states` it has no row for: the states of a machine a program declares, which no
    version holds, so no state a row of its history names lacks one. A row it adds has no role."""
    mid = machine_id(db, machine)
    held = set(db.execute(select(machine_states.c.key).where(machine_states.c.machine_id == mid)).scalars())
    rows = [
        {"id": str(uuid.uuid7()), "machine_id": mid, "key": key, "label": key, "role": None}
        for key in dict.fromkeys(states)
        if key not in held
    ]
    if rows:
        forget(db)
        db.execute(sqlite.insert(machine_states).on_conflict_do_nothing(), rows)


#: The machine's id, its state's and its active version's, in one statement, built once.
_REFS = select(
    machines.c.id,
    select(machine_states.c.id)
    .where(machine_states.c.machine_id == machines.c.id, machine_states.c.key == bindparam("state"))
    .scalar_subquery(),
    select(machine_active.c.machine_version_id).where(machine_active.c.machine_id == machines.c.id).scalar_subquery(),
).where(machines.c.name == bindparam("machine"))


def ids(db: Connection, machine: str, state: str | None) -> Refs:
    """The ids `machine`, its `state` and its active version go by. Raises `UndeclaredState` for a state the machine
    declares in no version it activated."""
    params = {"machine": machine, "state": state}
    found = db.execute(_REFS, params).first()
    if found is None:
        machine_id(db, machine)
        found = db.execute(_REFS, params).one()
    mid, sid, version = found
    if state is not None and sid is None:
        raise UndeclaredState(f"{machine}: no version declares the state {state}")
    return Refs(mid, sid, version)


def id_of(name: str | ColumnElement[str]) -> ColumnElement[str]:
    """The id of the machine `name` as a value in a statement: null for a name no row holds."""
    return select(machines.c.id).where(machines.c.name == name).scalar_subquery()


def ids_of(names: Collection[str]) -> Select[tuple[str]]:
    """The ids of the machines `names`, as a set to test a column against."""
    return select(machines.c.id).where(machines.c.name.in_(names))


def name_of(machine: ColumnElement[str]) -> ColumnElement[str]:
    """The name of the machine whose id `machine` holds, as a column to read."""
    return select(machines.c.name).where(machines.c.id == machine).scalar_subquery()


def key_of(state: ColumnElement[str]) -> ColumnElement[str]:
    """The key of the state whose id `state` holds, as a column to read; null for a null id."""
    return select(machine_states.c.key).where(machine_states.c.id == state).scalar_subquery()


def hash_of(version: ColumnElement[str]) -> ColumnElement[str]:
    """The hash of the machine version whose id `version` holds, as a column to read; null for a null id."""
    return select(machine_versions.c.hash).where(machine_versions.c.id == version).scalar_subquery()


__all__ = ["Refs", "UndeclaredState", "declare", "hash_of", "id_of", "ids", "ids_of", "key_of", "machine_id", "name_of"]
