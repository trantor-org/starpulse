"""The read routes of the machines and daily reports."""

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


class DailyReportItem(_Api):
    """One bucket of a daily report: the transitions counted, and the summed length, Model steps and WTE of the Stays
    they ended."""

    bucket: str
    count: int
    seconds: float
    steps: int
    wte: float


class DailyReports(_Api):
    """`GET /api/daily-reports`: the buckets of one machine's range, empty when it made no move in it."""

    items: list[DailyReportItem]
