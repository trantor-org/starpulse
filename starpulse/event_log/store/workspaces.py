"""The workspace records: one row a task, written by the store's writer."""

from typing import Any

from sqlalchemy import Engine, select

from starpulse.event_log.readmodel import task_uuid
from starpulse.event_log.schema.tables import workspaces

__all__ = ["WorkspaceRecords"]

#: The record as the API and a policy's condition name its fields.
_FIELDS = (
    workspaces.c.kind,
    workspaces.c.folder,
    workspaces.c.made_on.label("madeOn"),
    workspaces.c.ready_on.label("readyOn"),
    workspaces.c.removed_on.label("removedOn"),
)


class WorkspaceRecords:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def read(self, task: str) -> dict[str, Any] | None:
        """The record of the task `task` names by key or UUID, removed or not."""
        with self._engine.connect() as db:
            row = db.execute(select(*_FIELDS).where(workspaces.c.task_id == task_uuid.of(task))).mappings().first()
        return None if row is None else dict(row)

    def folders(self, task_id: str) -> list[str]:
        """Each folder made for the workspace of the task with UUID `task_id`, oldest first."""
        with self._engine.connect() as db:
            row = db.execute(
                select(workspaces.c.earlier, workspaces.c.folder).where(workspaces.c.task_id == task_id)
            ).first()
        return [] if row is None else list(dict.fromkeys([*(row.earlier or []), row.folder]))

    def keep(self, task_id: str, kind: str, folder: str, *, replaces: str | None = None) -> None:
        """Record the workspace made for a task; a record not removed is replaced only where its folder is `replaces`."""
        from starpulse.event_log.writer import client  # noqa: PLC0415 -- loading a board loads no pydantic
        from starpulse.event_log.writer.writes import KeepWorkspace  # noqa: PLC0415 -- loading a board loads no pydantic

        client.write(self._engine, KeepWorkspace(task_id=task_id, kind=kind, folder=folder, replaces=replaces))

    def end(self, task_id: str) -> None:
        from starpulse.event_log.writer import client  # noqa: PLC0415 -- loading a board loads no pydantic
        from starpulse.event_log.writer.writes import EndWorkspace  # noqa: PLC0415 -- loading a board loads no pydantic

        client.write(self._engine, EndWorkspace(task_id=task_id))
