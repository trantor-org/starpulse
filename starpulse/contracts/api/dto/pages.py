"""The read routes of the machines."""

from starpulse.contracts.api._base import _Api
from starpulse.contracts.api.dto.machine_definition import MachineLink, MachineType


class MachineRow(_Api):
    """A machine of `GET /api/machines`: its name, its declared `type` and the links of the machines it runs under."""

    name: str
    type: MachineType
    parents: list[MachineLink] = []


class MachinePage(_Api):
    """`GET /api/machines`: one page of the declared machines by name, and how many the filter keeps."""

    items: list[MachineRow]
    total: int
