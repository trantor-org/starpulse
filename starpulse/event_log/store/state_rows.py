"""The rows that give each stored machine and each of its states an id that outlives a re-key.

A write carries a state's id as `uuid` beside its key. The rows are the one authority for ids: a stored version, kept by
a hash that ignores them, never holds one. A state a later version drops keeps its row, with no role, for the history
that names it points at the row; a version that declares it again takes its id back.
"""

import uuid
from collections.abc import Callable, Collection, Mapping
from typing import Any, NamedTuple

from sqlalchemy import Connection, delete, insert, select, update

from starpulse.contracts.values.spelling import spelled
from starpulse.contracts.values.state_values import Role
from starpulse.event_log.machines.held import forget
from starpulse.event_log.machines.held import held as held_read
from starpulse.event_log.machines.machine_refs import declare, machine_id
from starpulse.event_log.store.policy_registry import GOVERNING
from starpulse.event_log.store.tables import (
    TASK_MACHINE,
    board_ends,
    machine_active,
    machine_states,
    machine_versions,
    machines,
    policies,
)
from starpulse.machine_engine.model.state_roles import spoken
lazy from starpulse.event_log.schema.store_rows import MachineStateRow
lazy from starpulse.machine_engine.model.compiled import MachineDefinitionError, declared_role

#: Folds rows into one: a row's step releases the GIL, so 28 rows took 123 ms beside 4 busy threads and one takes 9 ms.
FOLD = {"sqlite": "group_concat", "postgresql": "string_agg"}
_KEYED_IDS = (
    f"""("id" || ' ' || "key", '\n') FROM (SELECT "id", "key" FROM "{machine_states.name}" ORDER BY "id") AS s"""
)


#: What a held state table reads: each machine's active version and each state row, so a signal moves with either.
MACHINES = (
    f'SELECT (SELECT group_concat("machine_id" || "machine_version_id") FROM'
    f' (SELECT "machine_id", "machine_version_id" FROM "{machine_active.name}" ORDER BY "machine_id")),'
    f' (SELECT group_concat("id" || "key" || "label" || coalesce("role", \'\')) FROM'
    f' (SELECT "id", "key", "label", "role" FROM "{machine_states.name}" ORDER BY "id")),'
    f' (SELECT group_concat("hash") FROM (SELECT "hash" FROM "{policies.name}" ORDER BY "id"))'
)


#: The ids of the Board states that end a Task, whatever their role: the Board crate's `END_STATE_IDS`.
END_STATE_IDS = f'SELECT "id" FROM "{board_ends.name}"'
_ACTIVE_BOARD = (
    f'FROM "{machines.name}" AS m JOIN "{machine_active.name}" AS a ON a."machine_id" = m."id"'
    f' JOIN "{machine_versions.name}" AS v ON v."id" = a."machine_version_id",'
)
_STATE_OF_BOARD = f'CROSS JOIN "{machine_states.name}" AS s ON s."machine_id" = m."id" AND s."key"'
#: Fills `board_ends` from the active Board version: each state it names in `rests`, then each it marks final; a state
#: that is both keeps its first place. `CROSS JOIN` keeps the document scan outside the state lookup: the planner else
#: parses the document once per state. The Board crate's `STORE_ENDS` is the same statement.
_STORE_ENDS = (
    f'INSERT OR IGNORE INTO "{board_ends.name}" ("id", "rests", "position")'
    f' SELECT s."id", 1, r."key" {_ACTIVE_BOARD} json_each(v."document", \'$.rests\') AS r {_STATE_OF_BOARD} = r."value"'
    f" WHERE m.\"name\" = '{TASK_MACHINE}'"
    f' UNION ALL SELECT s."id", 0, j."id" {_ACTIVE_BOARD} json_each(v."document", \'$.states\') AS j'
    f' {_STATE_OF_BOARD} = j."key"'
    f" WHERE m.\"name\" = '{TASK_MACHINE}' AND json_extract(j.\"value\", '$.final')"
    " ORDER BY 2 DESC, 3"
)


class StateRow(NamedTuple):
    id: str
    machine_id: str
    key: str
    label: str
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
    new one; a row of a state `states` lacks stays with no role. Raises `MachineDefinitionError` for an id two states
    carry or another machine's state holds."""
    forget(db)
    held = machine_id(db, machine)
    own = machine_states.c.machine_id == held
    claimed = set(carried.values())
    taken = select(machine_states.c.id).where(machine_states.c.id.in_(claimed), ~own)
    if len(claimed) != len(carried) or db.execute(taken).first() is not None:
        raise MachineDefinitionError(f"{machine}: each state's uuid must be its own, held by no other state")
    held_rows = db.execute(
        select(machine_states.c.key, machine_states.c.id, machine_states.c.label, machine_states.c.role).where(own)
    ).all()
    held_ids = [(key, state, label) for key, state, label, _ in held_rows]
    for key, state, _ in held_ids:
        if key in carried and carried[key] != state and _named(db, state):
            raise MachineDefinitionError(f"{machine}: the uuid of state {key} cannot change while a row names it")
    kept = {key: state for key, state, _ in held_ids if state not in claimed}
    rows = []
    for key, body in states.items():
        found = carried.get(key) or kept.get(key)
        role = declared_role(body or {})
        label = (body or {}).get("label", key)
        row = MachineStateRow(id=found or str(uuid.uuid7()), machine_id=held, key=key, label=label, role=role)
        rows.append(row.model_dump())
    named = {row["id"] for row in rows}
    rows += [
        {"id": state, "machine_id": held, "key": key, "label": label, "role": None}
        for key, state, label in held_ids
        if state not in named and key not in states
    ]
    # Only what differs is written: a delete of a parent row scans every table that names it, and the rows of an unchanged
    # machine are most of what an import writes, each under the store's one write lock.
    have = {state: (key, label, role) for key, state, label, role in held_rows}
    wanted = {row["id"]: row for row in rows}
    gone = [state for state, (key, _, _) in have.items() if state not in wanted or wanted[state]["key"] != key]
    if gone:
        db.execute(delete(machine_states).where(machine_states.c.id.in_(gone)))
    for state, (_, label, role) in have.items():
        if state in wanted and state not in gone and (wanted[state]["label"], wanted[state]["role"]) != (label, role):
            db.execute(
                update(machine_states)
                .where(machine_states.c.id == state)
                .values(label=wanted[state]["label"], role=wanted[state]["role"])
            )
    if fresh := [row for state, row in wanted.items() if state not in have or state in gone]:
        db.execute(insert(machine_states), fresh)
    if machine == TASK_MACHINE:
        db.execute(delete(board_ends))
        db.exec_driver_sql(_STORE_ENDS)


def _named(db: Connection, state: str) -> bool:
    """Whether any row of the store points at the state `state`."""
    named = (
        column
        for table in machine_states.metadata.tables.values()
        for column in table.c
        if any(foreign.column is machine_states.c.id for foreign in column.foreign_keys)
    )
    return any(db.execute(select(column).where(column == state).limit(1)).first() for column in named)


def rows_of(db: Connection, machine: str) -> list[StateRow]:
    """`machine`'s state rows, by key."""
    return rows_of_machines(db, [machine]).get(machine, [])


def rows_of_machines(db: Connection, names: Collection[str]) -> dict[str, list[StateRow]]:
    """The state rows of each machine of `names` that has any, by key, in one statement."""
    found = db.execute(
        select(
            machines.c.name,
            machine_states.c.id,
            machine_states.c.machine_id,
            machine_states.c.key,
            machine_states.c.label,
            machine_states.c.role,
        )
        .join(machines, machines.c.id == machine_states.c.machine_id)
        .where(machines.c.name.in_(names))
        .order_by(machine_states.c.key)
    )
    rows: dict[str, list[StateRow]] = {}
    for name, *row in found:
        rows.setdefault(name, []).append(StateRow(*row))
    return rows


def keyed_ids(db: Connection) -> str | None:
    """Every state row's id and key: what a record answered with ids is stale against."""
    return db.exec_driver_sql(f"SELECT {FOLD[db.dialect.name]}{_KEYED_IDS}").scalar()


def spelled_names(states: Mapping[str, Any]) -> dict[str, str]:
    """The key each of a document's `states` is named by, a key, a label or an alias, in any case."""
    names = {key.casefold(): key for key in states} | {spoken(key): key for key in states}
    for key, body in states.items():
        for name in (*(body or {}).get("aliases", ()), (body or {}).get("label", key)):
            names[name.casefold()] = key
    return names


class StateTable(NamedTuple):
    """One machine's states as the fold reads them: the id of each key, the role of each id, the key each name (a label,
    an alias or a key, in any case) names, the ids of the states marked as an end and of the Done one, the role key
    each meaning is named by, and each retired name as declared."""

    ids: Mapping[str, str]
    roles: Mapping[str, str | None]
    names: Mapping[str, str]
    keys: Mapping[str, str]
    labels: Mapping[str, str] = {}
    ends: frozenset[str] = frozenset()
    done: str | None = None
    meanings: Mapping[str, str] = {}
    aliases: tuple[str, ...] = ()


class StateIndex:
    """The ids of one machine's states, loaded on the first resolve: what the fold stores a Task's state as.

    An Event written with the state's key resolves by it; one stored with a label resolves through the legacy mapping,
    which only the fold reads: the machine's label, alias or key as written, in any case."""

    def __init__(self, load: Callable[[], StateTable], retire: Callable[[str], None] | None = None) -> None:
        self._load = load
        self._retire = retire
        self._table: StateTable | None = None

    def _held(self) -> StateTable:
        if self._table is None:
            self._table = self._load()
        return self._table

    def resolve(self, key: str | None, label: str) -> str | None:
        """The id of the state `key` names, else of the one `label` names. A state the machine has no row for is made
        one with no role, when the index can write; None when it cannot, or `label` is empty."""
        table = self._held()
        if key and (found := table.ids.get(spelled(key, table.ids))):
            return found
        if found := self.find(label):
            return found
        if not (label := label.strip()) or self._retire is None:
            return None
        self._retire(label)
        self._table = None
        return self._held().ids.get(label)

    def find(self, label: str) -> str | None:
        """The id of the state `label` names, as `key_of` reads it; None for a state the machine has no row for."""
        return self._held().ids.get(self.key_of(label) or "")

    def key_of(self, label: str) -> str | None:
        """The key of the state `label` names, by label, alias or key in any spelling; None for one the machine lacks."""
        names = self._held().names
        return names.get(spelled(label.strip().casefold(), names))

    def spelling_of(self, name: str) -> str:
        """`name` as the machine declares it, a key, label or alias that differs only in case or punctuation; one declared
        exactly, or not at all, is itself."""
        table = self._held()
        declared = (*table.ids, *table.labels.values(), *table.aliases)
        if name in declared:
            return name
        cased = name.casefold()
        return next((each for each in declared if each.casefold() == cased), None) or spelled(name, declared)

    def key_of_id(self, state_id: str | None) -> str | None:
        """The key of the state of `state_id`, or None."""
        return self._held().keys.get(state_id or "")

    def role_of(self, state_id: str | None) -> str | None:
        """The role the state of `state_id` declares, or None."""
        return self._held().roles.get(state_id or "")

    def ends(self, state_id: str | None) -> bool:
        """Whether the machine marks the state of `state_id` as an end, final or resting."""
        return state_id in self._held().ends

    def done(self, state_id: str | None) -> bool:
        """Whether `state_id` is where the work is done, the first of the machine's `rests`, else of its final states, that declares no `final` role."""
        return state_id is not None and state_id == self._held().done

    def means(self, state_id: str | None, meaning: str) -> bool:
        """Whether the state of `state_id` declares the role the engine's `meaning` is named by, as `StateRoles.meant`."""
        role = self._held().meanings.get(meaning)
        return role is not None and self.role_of(state_id) == role

    def final_label(self) -> str | None:
        """The label of the machine's final state, which an archived Task holds; None when it declares none."""
        table = self._held()
        return next(
            (table.labels.get(key, key) for key, id_ in table.ids.items() if table.roles.get(id_) == Role.FINAL), None
        )


def _table(db: Connection, machine: str) -> StateTable:
    rows = rows_of(db, machine)
    ids = {row.key: row.id for row in rows}
    document = db.execute(
        select(machine_versions.c.document)
        .select_from(machine_active)
        .join(machine_versions, machine_active.c.machine_version_id == machine_versions.c.id)
        .join(machines, machines.c.id == machine_active.c.machine_id)
        .where(machines.c.name == machine)
    ).scalar()
    declared = (document or {}).get("states", {})
    labels = {row.key: row.label for row in rows}
    names = spelled_names(declared)
    for row in rows:  # a state no version declares is still named by the key and label it was kept with
        names.setdefault(row.key.casefold(), row.key)
        names.setdefault(row.label.casefold(), row.key)
    roles = {row.id: row.role for row in rows}
    stored = select(board_ends.c.id).order_by(board_ends.c.rests.desc(), board_ends.c.position)
    marked = [state for state in db.execute(stored).scalars() if state in roles]  # none of another machine's
    ends = frozenset(marked)
    done = next((state for state in marked if roles[state] != Role.FINAL), None)
    written = [row.document for row in db.execute(GOVERNING.order_by(policies.c.name))]
    meanings = {
        meaning: key for each in written if each.get("on") for meaning, key in (each.get("roles") or {}).items()
    }
    keys = {row.id: row.key for row in rows}
    aliases = tuple(alias for body in declared.values() for alias in (body or {}).get("aliases", ()))
    return StateTable(ids, roles, names, keys, labels, ends, done, meanings, aliases)


def state_index(db: Connection, machine: str) -> StateIndex:
    """The `StateIndex` of `machine`'s active version, read on `db` when first asked. A state it has no row for is
    declared with no role, the label as its key and label, so a version that declares it later takes it over."""
    return StateIndex(
        lambda: held_read(db, ("states", machine), MACHINES, lambda: _table(db, machine)),
        lambda label: declare(db, machine, [label]),
    )
