"""The read routes of the machines."""

from pydantic import Field

from starpulse.contracts.api._base import _Api
from starpulse.contracts.api.dto.machine_definition import (
    MACHINE_ARCHIVE_REASON,
    MACHINE_PARENTS,
    MACHINE_TYPE,
    MachineLink,
    MachineType,
)
from starpulse.contracts.api.dto.task.graph import GraphMove


class MachineRow(_Api):
    """A machine of `GET /api/v1/machines`: its name, its declared `type` and the links of the machines it runs under."""

    name: str = Field(description="The machine's name.")
    type: MachineType = Field(description=MACHINE_TYPE)
    parents: list[MachineLink] = Field([], description=MACHINE_PARENTS)
    etag: str | None = Field(
        None,
        description="Covers the fields a caller can edit; null where the reply carries none.",
        json_schema_extra={"readOnly": True},
    )
    archiveReason: str | None = Field(None, description=MACHINE_ARCHIVE_REASON, json_schema_extra={"readOnly": True})


class TaskMoves(_Api):
    """`GET /api/v1/tasks/{id}/moves`: the verdict on each column the task may move to, judged now."""

    items: list[GraphMove] = Field(
        description="One verdict for each column it may move to; empty when it may move to none."
    )
