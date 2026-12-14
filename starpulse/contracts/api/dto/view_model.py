"""The body of `GET /api/views/{key}/model`: what one View draws, already grouped, ordered and counted. Columns come in lane order,
their stacks and Cards in display order (the newest milestone first, none last), a Card holding the drawn fields of a
`TaskSummary` with an empty one left out, `off` holds the listed Tasks no column draws,
`rows` the rows of the machines a Card's status line reads, and a stream `from` `position` carries each later change."""

from typing import Literal

from pydantic import JsonValue

from starpulse.contracts.api._base import _Api
from starpulse.contracts.api.dto.snapshot import Roles
from starpulse.contracts.api.dto.task_graph import GraphMachine, MachineTask, MilestoneCount, SettledTask


class MilestoneStack(_Api):
    milestone: str | None
    cards: list[JsonValue]


class Column(_Api):
    state: str
    label: str
    count: int
    stacks: list[MilestoneStack]


class KanbanModel(_Api):
    taskPrefix: str
    roles: Roles
    machines: list[GraphMachine]
    columns: list[Column]
    off: list[JsonValue]
    settled: list[SettledTask]
    milestoneDone: list[MilestoneCount]
    archivedToday: int
    rows: list[MachineTask]


class ViewModel(_Api):
    view: str
    template: str
    shaper: Literal["group-by-state", "layout", "list", "raw"]
    position: int
    model: KanbanModel
