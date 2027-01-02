"""The body of `GET /api/v1/tasks/{id}/workspace`."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import Field

from starpulse.contracts.api._base import _Api

__all__ = ["WorkspaceV1"]


class WorkspaceV1(_Api):
    id: UUID = Field(description="The UUID of its row. Output only.", json_schema_extra={"readOnly": True})
    kind: Literal["harness", "commands"] = Field(
        description="What makes and removes it: `harness`, the program its sessions run in, or `commands`, the commands "
        "the config names."
    )
    folder: str = Field(description="Where the task's sessions work.")
    madeOn: datetime = Field(description="When its making began.")
    readyOn: datetime | None = Field(description="When it was ready to work in; null until it is.")
    removedOn: datetime | None = Field(description="When it was removed; null while it stands.")
