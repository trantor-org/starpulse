"""The machines the store holds, written through the API: create, upsert over a base and retire.

Every version stays in `machine_versions`; a retired machine only loses its active row. No start or reload
reads a definition file: `starpulse machines import` is the one way a file reaches the store.
"""

from collections.abc import Callable, Collection, Mapping
from pathlib import Path
from typing import Any

from sqlalchemy import Connection, Engine

from starpulse.contracts.writer import writer
from starpulse.event_log import events
from starpulse.event_log import held as held_reads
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
    StaleBase,
    StrandedTasks,
    version_hashes,
)
from starpulse.machine_engine.adapters.machine_files import validate
from starpulse.machine_engine.model.compiled import MachineDefinitionError, compile_document

__all__ = ["MachineStore", "MissingMachine", "RefusedRetire"]

_EVERY_TASK = 2**31 - 1
#: The error each refusal code of the store's writer is raised as.
_REFUSALS: dict[str, type[Exception]] = {
    "invalid_machine": MachineDefinitionError,
    "stale_base": StaleBase,
    "stranded_tasks": StrandedTasks,
    "missing_machine": MissingMachine,
    "refused_retire": RefusedRetire,
}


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

    def retired_definitions(self) -> dict[str, tuple[str, Mapping[str, Any]]]:
        return self.registry.retired_definitions()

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
        if within is None and revision is None and (made := self._activated_by_writer(document, None)) is not None:
            return made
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
        if within is None and revision is None and (made := self._activated_by_writer(document, base)) is not None:
            return made
        return self.registry.activate(
            document, self._live(name), base=base, within=lanes_resolved(name, within), revision=revision
        )

    def retire(self, name: str) -> None:
        from starpulse.event_log.writer.writes import RetireMachine  # noqa: PLC0415 -- loading a board loads no pydantic

        if self._sent(RetireMachine(machine=name, by=writer())) is None:
            self.registry.retire(name)

    def _activated_by_writer(self, document: Mapping[str, Any], base: str | None) -> str | None:
        """The hash the store's writer activated `document` under over `base`; None when no writer holds the store. The
        writer moves the Board's Tasks and resolves their lane ids itself."""
        from starpulse.event_log.writer import client  # noqa: PLC0415 -- loading a board loads no pydantic
        from starpulse.event_log.writer.writes import ActivateMachine  # noqa: PLC0415 -- same

        if not client.routes(self._engine.url.database):
            return None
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
        return self._sent(write)

    def _sent(self, write: Any) -> Any:
        """The store writer's answer to `write`, None when no writer holds the store; a refusal raises as its own error."""
        from starpulse.event_log.writer import client  # noqa: PLC0415 -- loading a board loads no pydantic

        try:
            answer = client.send(self._engine.url.database, write)
        except client.WriteInvalid as refusal:
            raise _REFUSALS[refusal.code](str(refusal)) from refusal
        if answer is not None:
            held_reads.drop(self._engine)
        return answer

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
