"""The machines the store holds, written through the API: create, upsert over a base and retire.

Every version stays in `machine_versions`; a retired machine only loses its active row. No start or reload
reads a definition file: `starpulse machines import` is the one way a file reaches the store.
"""

from collections.abc import Callable, Collection, Mapping
from typing import Any

from sqlalchemy import Connection, Engine

from starpulse.event_log.readmodel.lanes import resolve_held
from starpulse.event_log.readmodel.read_model import ReadModel
from starpulse.event_log.store import state_rows
from starpulse.event_log.store.event_store import EventStore
from starpulse.event_log.store.machine_registry import (
    TASK_MACHINE,
    LiveTask,
    MachineRegistry,
    MissingMachine,
    RefusedRetire,
)
from starpulse.machine_engine.model.machine_definition import MachineDefinitionError

__all__ = ["MachineStore", "MissingMachine", "RefusedRetire"]

_EVERY_TASK = 2**31 - 1


def lanes_resolved(
    name: object, within: Callable[[Connection], None] | None = None
) -> Callable[[Connection], None] | None:
    """`within`, then for the Board machine the lane ids its Tasks lack, in the activating transaction."""
    if name != TASK_MACHINE:
        return within

    def run(db: Connection) -> None:
        if within is not None:
            within(db)
        resolve_held(db, state_rows.state_index(db, TASK_MACHINE))

    return run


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

    def read[T](self, query: Callable[[Connection], T]) -> T:
        """What `query` reads from the store's database."""
        with self._engine.connect() as db:
            return query(db)

    def create(
        self,
        document: Mapping[str, Any],
        within: Callable[[Connection], None] | None = None,
        revision: Callable[[Connection, str | None], str | None] | None = None,
    ) -> str:
        """Activate `document` as a machine the store has no active version of, with `within` run in the same
        transaction and `revision` as in `activate`; `StaleBase` when the name is taken."""
        live = self._live(document.get("name"))
        return self.registry.activate(
            document, live, base=None, within=lanes_resolved(document.get("name"), within), revision=revision
        )

    def put(
        self,
        name: str,
        document: Mapping[str, Any],
        base: str,
        within: Callable[[Connection], None] | None = None,
        revision: Callable[[Connection, str | None], str | None] | None = None,
    ) -> str:
        """Activate `document` over the version `base` names, with `within` run in the same transaction and `revision` as in
        `activate`. Raises `MissingMachine` for a name with no active version, `StaleBase` and `StrandedTasks` as `activate` does."""
        if document.get("name") != name:
            raise MachineDefinitionError(f"{name}: the definition is named {document.get('name')}")
        if self.active_hash(name) is None:
            raise MissingMachine(name)
        return self.registry.activate(
            document, self._live(name), base=base, within=lanes_resolved(name, within), revision=revision
        )

    def retire(self, name: str) -> None:
        self.registry.retire(name)

    def _live(self, name: object) -> list[LiveTask]:
        """The Tasks a change to `name` must carry across: the Board machine's, none for any other."""
        return self.live_tasks() if name == TASK_MACHINE else []

    def live_tasks(self) -> list[LiveTask]:
        """Every Task with a State, archived ones included (a Task that only ever archived has none to carry)."""
        rows = ReadModel(self._engine).since(0, _EVERY_TASK)
        return [
            LiveTask(
                row["id"],
                row["state_key"] or row["state"],
                row["version"],
                row["archived_on"] is not None,
                row["state"],
            )
            for row in rows
            if row["state"]
        ]
