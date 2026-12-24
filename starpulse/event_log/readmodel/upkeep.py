"""The named writes of the store's upkeep that delete the read model's rows: a machine's adopted rows and what the
retention prune deletes. Their twins are in `writer/program/src/upkeep.rs`."""

from typing import Any, ClassVar

from pydantic import field_serializer
from sqlalchemy import Connection, delete, exists, or_, select

from starpulse.event_log import machine_refs
from starpulse.event_log.readmodel.queries import state_named
from starpulse.event_log.readmodel.tables import machine_tasks, tasks
from starpulse.event_log.store.board_tables import machine_states
from starpulse.event_log.tables import documents, pull_requests, stored, task_links
from starpulse.event_log.writer.writes import Write

__all__ = ["PRUNE_BATCH", "DropMachineRows", "Prune"]

#: The tasks one write deletes, so a writer waits on the prune only that long.
PRUNE_BATCH = 200


class DropMachineRows(Write):
    """Delete the rows `machine_tasks` holds for `machine`."""

    name: ClassVar[str] = "drop_machine_rows"
    repeatable: ClassVar[bool] = True
    machine: str

    def apply(self, db: Connection) -> None:
        db.execute(delete(machine_tasks).where(machine_tasks.c.machine_id == machine_refs.id_of(self.machine)))


class Prune(Write):
    """Delete up to `PRUNE_BATCH` tasks that entered the lane `done`, or an archive's final state, before
    `entered_before`, and once no more are left each pull request closed before `closed_before` that no task links.
    Answers the `tasks` and `pulls` deleted and the `paths` of the docs those tasks owned."""

    name: ClassVar[str] = "prune"
    done: str
    entered_before: float
    closed_before: str

    @field_serializer("entered_before", when_used="json")
    def _moment(self, entered_before: float) -> str:
        return stored(entered_before)

    def apply(self, db: Connection) -> dict[str, Any]:
        archived = tasks.c.state_id.in_(select(machine_states.c.id).where(machine_states.c.role == "final"))
        gone = or_(tasks.c.state_id == state_named(self.done), archived)
        entered = tasks.c.entered_on < self.entered_before
        chosen = select(tasks.c.uuid.label("uuid")).where(gone, entered).limit(PRUNE_BATCH)
        uuids = db.execute(chosen).scalars().all()
        paths = db.execute(select(documents.c.path).where(documents.c.task_id.in_(uuids))).scalars().all()
        db.execute(delete(tasks).where(tasks.c.uuid.in_(uuids)))
        pulls = 0
        if len(uuids) < PRUNE_BATCH:
            linked = exists().where(task_links.c.pull_request_id == pull_requests.c.id)
            closed = pull_requests.c.state.in_(("MERGED", "CLOSED")), pull_requests.c.updated_on < self.closed_before
            pulls = db.execute(delete(pull_requests).where(*closed, ~linked)).rowcount
        return {"tasks": len(uuids), "pulls": pulls, "paths": list(paths)}
