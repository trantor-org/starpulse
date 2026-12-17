"""The read routes of the machines."""

from pydantic import Field

from starpulse.contracts.api._base import _Api
from starpulse.contracts.api.dto.machine_definition import MachineLink, MachineType
from starpulse.contracts.api.dto.task_detail import DetailMachineTask
from starpulse.contracts.api.dto.task_graph import MachineTask


class MachineRow(_Api):
    """A machine of `GET /api/machines`: its name, its declared `type` and the links of the machines it runs under."""

    name: str
    type: MachineType
    parents: list[MachineLink] = []


class MachinePage(_Api):
    """`GET /api/machines`: one page of the declared machines by name, and how many the filter keeps."""

    items: list[MachineRow]
    total: int


class MachineTaskPage(_Api):
    """`GET /api/tasks/{id}/rows`: every machine row of one task, each with its trail, and the stream position they were read at."""

    position: int = Field(..., description="The stream position the rows were read at.")
    items: list[MachineTask]


class MachineRowPage(_Api):
    """`GET /api/machines/{name}/rows`: the rows one machine holds, none with a trail, and the stream position they were read at."""

    position: int = Field(..., description="The stream position the rows were read at.")
    items: list[DetailMachineTask]
