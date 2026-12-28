"""The body of `GET /api/v1/tasks/{id}/workspace`."""

from datetime import datetime
from typing import Literal

from pydantic import Field

from starpulse.contracts.api._base import _Api

__all__ = ["WorkspaceV1"]


class WorkspaceV1(_Api):
    kind: Literal["harness", "commands"]
    folder: str = Field(description="Where the task's sessions work.")
    madeOn: datetime
    readyOn: datetime | None
    removedOn: datetime | None
