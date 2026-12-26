"""The read routes of the machines."""

from pydantic import Field

from starpulse.contracts.api._base import _Api
from starpulse.contracts.api.dto.machine_definition import MachineLink, MachineType
from starpulse.contracts.api.dto.task_graph import GraphMove


class MachineRow(_Api):
    """A machine of `GET /api/v1/machines`: its name, its declared `type` and the links of the machines it runs under."""

    name: str
    type: MachineType
    parents: list[MachineLink] = []
    etag: str | None = Field(
        None,
        description="Covers the fields a caller can edit; `/api/v1` sends it.",
        json_schema_extra={"readOnly": True},
    )
    archiveReason: str | None = Field(None, json_schema_extra={"readOnly": True})


class TaskMoves(_Api):
    """`GET /api/v1/tasks/{id}/moves`: the verdict on each column the task may move to, judged now."""

    items: list[GraphMove]
