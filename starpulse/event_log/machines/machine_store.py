"""The machines the store holds, written through the API: create, upsert over a base and retire.

Every version stays in `machine_versions`; a retired machine only loses its active row. No start or reload
reads a definition file: `starpulse machines import` is the one way a file reaches the store. The Board's Rust rules
make every write, since the tasks an activation moves are the Board's: in the store's writer, or here when none holds
the store.
"""

import json
from collections.abc import Callable, Collection, Mapping
from pathlib import Path
from typing import Any

import _starpulse_board
from sqlalchemy import Connection, Engine, select

from starpulse.contracts.requests.writer import writer
from starpulse.contracts.values.spelling import spelled
from starpulse.event_log.database.pinned import writing
from starpulse.event_log.log import events
from starpulse.event_log.machines import held as held_reads
from starpulse.event_log.schema.tables import machines, roles
from starpulse.event_log.store import state_rows
from starpulse.event_log.store.event_store import EventStore
from starpulse.event_log.store.machine_registry import (
    MachineRegistry,
    MissingMachine,
    RefusedRetire,
    StaleBase,
    StrandedTasks,
    version_hashes,
)
from starpulse.machine_engine import validate
from starpulse.machine_engine.model.compiled import MachineDefinitionError, compile_document

__all__ = ["MachineStore", "MissingMachine", "RefusedRetire", "RoleInUse"]


class RoleInUse(ValueError):
    """A role list that drops a role a live state, an open task or a policy names."""


#: The error each refusal code of the rules is raised as.
_REFUSALS: dict[str, type[Exception]] = {
    "invalid_machine": MachineDefinitionError,
    "stale_base": StaleBase,
    "stranded_tasks": StrandedTasks,
    "missing_machine": MissingMachine,
    "refused_retire": RefusedRetire,
    "role_in_use": RoleInUse,
}


class MachineStore:
    def __init__(self, engine: Engine, store: EventStore | None = None) -> None:
        self._engine = engine
        self._store = store or EventStore(engine)
        self.registry = MachineRegistry(engine, self._store)

    def active_hash(self, name: str) -> str | None:
        return self.registry.active_hash(name)

    def definition(self, digest: str) -> Mapping[str, Any]:
        return self.registry.definition(digest)

    def active_definitions(self, names: Collection[str] | None = None) -> dict[str, Mapping[str, Any]]:
        return self.registry.active_definitions(names)

    def retired_definitions(self) -> dict[str, tuple[str, Mapping[str, Any], str | None]]:
        return self.registry.retired_definitions()

    def ids(self) -> dict[str, str]:
        """The id of each machine's row, by its name."""
        with self._engine.connect() as db:
            return {row.name: row.id for row in db.execute(select(machines.c.name, machines.c.id))}

    def read[T](self, query: Callable[[Connection], T]) -> T:
        """What `query` reads from the store's database."""
        with self._engine.connect() as db:
            return query(db)

    def roles(self) -> tuple[list[dict[str, Any]], int]:
        """The role list, the listed ones in their order before the dropped ones, and its version."""
        query = select(roles.c.id, roles.c.key, roles.c.label, roles.c.retired, roles.c.version).order_by(
            roles.c.retired, roles.c.position
        )
        with self._engine.connect() as db:
            rows = db.execute(query).all()
        items = [{"id": row.id, "key": row.key, "label": row.label, "retired": row.retired} for row in rows]
        return items, max((row.version for row in rows), default=0)

    def put_roles(self, items: list[dict[str, str]]) -> None:
        """Make `items`, each a `key` and a `label`, the role list. Raises `RoleInUse` when it drops a role a live state, an
        open task or a policy names."""
        from starpulse.event_log.writer.writes import PutRoles  # noqa: PLC0415 -- loading a board loads no pydantic

        self._saved(PutRoles(items=items), _starpulse_board.put_roles)

    def create(self, document: Mapping[str, Any]) -> str:
        """Activate `document` as a machine the store has no active version of; `StaleBase` when the name is taken."""
        return self._activated(document, None)

    def put(self, name: str, document: Mapping[str, Any], base: str) -> str:
        """Activate `document` over the version `base` names. Raises `MissingMachine` for a name with no active version,
        `StaleBase` and `StrandedTasks` as `activate` does."""
        if document.get("name") != name:
            raise MachineDefinitionError(f"{name}: the definition is named {document.get('name')}")
        if self.active_hash(name) is None:
            raise MissingMachine(name)
        return self._activated(document, base)

    def activate(self, document: Mapping[str, Any]) -> str:
        """Make `document` the active version of its machine over whichever one is, and return its hash; a document that
        is already active changes only the state ids it carries. Raises `StaleBase` when another version became active
        meanwhile, and `StrandedTasks` naming the States and Tasks a missing mapping strands."""
        return self._activated(document, self.active_hash(str(document.get("name"))))

    def retire(self, name: str, reason: str | None = None) -> None:
        """Drop `name`'s active version, keeping every version and `reason`. Raises `MissingMachine` for a name with none, and
        `RefusedRetire` for the Board's machine or one an active machine lists as a submachine."""
        from starpulse.event_log.writer.writes import RetireMachine  # noqa: PLC0415 -- loading a board loads no pydantic

        self._saved(RetireMachine(machine=name, by=writer(), reason=reason), _starpulse_board.retire_machine)

    def _activated(self, document: Mapping[str, Any], base: str | None) -> str:
        """The hash `document` is activated under over `base`, the board's Tasks moved with it."""
        from starpulse.event_log.writer.writes import ActivateMachine  # noqa: PLC0415 -- loading a board loads no pydantic

        document = self._listed_roles(document)
        validate(document)
        name = document["name"]
        compile_document(dict(document), Path(name))
        stored = state_rows.without_ids(document)
        digest, alternate = version_hashes(stored)
        write = ActivateMachine(
            document=stored,
            carried=state_rows.carried_ids(document),
            digest=digest,
            alternate=alternate,
            base=base,
            activated=events.fields_of(events.DEFINITIONS, events.ACTIVATED, actor="starpulse", run=name),
            by=writer(),
        )
        return self._saved(write, _starpulse_board.activate_machine)

    def _listed_roles(self, document: Mapping[str, Any]) -> Mapping[str, Any]:
        """`document` with each state's `role` spelled as the role list names it."""
        states = document.get("states")
        if not isinstance(states, Mapping):
            return document  # the schema refuses it
        keys = [role["key"] for role in self.roles()[0]]
        named = {
            key: {**body, "role": spelled(body["role"], keys)}
            if isinstance(body, Mapping) and isinstance(body.get("role"), str)
            else body
            for key, body in states.items()
        }
        return {**document, "states": named}

    def _saved(self, write: Any, rules: Callable[[Connection, str], str]) -> Any:
        """What `write` answered, made by the store's writer, or here by its `rules` when none holds the store; a refusal
        raises as its own error."""
        from starpulse.event_log.writer import client  # noqa: PLC0415 -- loading a board loads no pydantic

        try:
            answer = client.send(self._engine.url.database, write)
        except client.WriteInvalid as refusal:
            raise _REFUSALS[refusal.code](str(refusal)) from refusal
        if answer is not None:
            held_reads.drop(self._engine)
            return answer
        with writing(self._engine) as db:
            held_reads.forget(db)
            try:
                return json.loads(rules(db, write.model_dump_json()))
            except _starpulse_board.Refused as refusal:
                code, error = refusal.args
                raise _REFUSALS[code](error) from refusal
