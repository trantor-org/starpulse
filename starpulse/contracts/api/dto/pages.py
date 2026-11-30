"""The paged and read routes of the done tasks and the machines."""

from starpulse.contracts.api._base import _Api
from starpulse.contracts.api.dto.machine_definition import MachineLink, MachineType
from starpulse.contracts.api.dto.task import RawTask


class DonePage(_Api):
    """`GET /api/done`: the next page of done tasks past their hot day, newest first, and whether older ones remain."""

    tasks: list[RawTask]
    more: bool


class MachineRow(_Api):
    """A machine of `POST /api/machines`: its name, its declared `type` and the links of the machines it runs under."""

    name: str
    type: MachineType
    parents: list[MachineLink] = []


class MachinePage(_Api):
    """`POST /api/machines`: one page of the declared machines by name, and how many the filter keeps."""

    items: list[MachineRow]
    total: int


class DailyReportItem(_Api):
    """One bucket of a daily report: the transitions counted and the summed length of the Stays they ended."""

    bucket: str
    count: int
    seconds: float


class DailyReports(_Api):
    """`POST /api/daily-reports`: the buckets of one machine's range, empty when it made no move in it."""

    items: list[DailyReportItem]
