"""The read routes of the machines."""

from pydantic import Field

from starpulse.contracts.api._base import _Api
from starpulse.contracts.api.dto.machine_definition import MachineLink, MachineType
from starpulse.contracts.api.dto.task_detail import DetailMachineTask
from starpulse.contracts.api.dto.task_graph import GraphMove, TrailStep
from starpulse.contracts.api.dto.task_graph import MachineRow as MachineRowFields
from starpulse.contracts.api.dto.transitions import SpendPhase


class MachineRow(_Api):
    """A machine of `GET /api/machines`: its name, its declared `type` and the links of the machines it runs under."""

    name: str
    type: MachineType
    parents: list[MachineLink] = []
    etag: str | None = Field(
        None,
        description="Covers the fields a caller can edit; `/api/v1` sends it.",
        json_schema_extra={"readOnly": True},
    )


class MachinePage(_Api):
    """`GET /api/machines`: one page of the machines by name, and how many the filter keeps."""

    items: list[MachineRow]
    total: int


class TaskRowStep(TrailStep):
    """One step of a task's trail on one machine, the Board's lanes included, and who made it."""

    by: str | None = Field(None, description="The actor that made the step, null where none was kept.")


class TaskRow(MachineRowFields):
    """One task's row on one machine, the Board's lanes included."""

    trail: list[TaskRowStep]
    finishedRounds: int = Field(0, description="The rounds of this machine the task finished; a lane is none.")


class MachineTaskPage(_Api):
    """`GET /api/tasks/{id}/rows`: every machine row of one task, the Board's first, and the stream position they were read
    at. Each trail is every step the event log holds of the row, oldest first; a machine that records no events keeps its
    newest steps."""

    position: int = Field(..., description="The stream position the rows were read at.")
    items: list[TaskRow]


class TaskMoves(_Api):
    """`GET /api/tasks/{id}/moves`: the verdict on each column the task may move to, judged now."""

    items: list[GraphMove]


class TaskSpend(_Api):
    """`GET /api/tasks/{id}/spend`: the task's tokens by phase; none on a server with no harness telemetry."""

    items: list[SpendPhase]


class MachineRowPage(_Api):
    """`GET /api/machines/{name}/rows`: the rows one machine holds, none with a trail, and the stream position they were read at."""

    position: int = Field(..., description="The stream position the rows were read at.")
    items: list[DetailMachineTask]
