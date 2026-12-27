"""The body of `GET /api/v1/tasks/{id}/record`: everything one open of a task draws but its spend, which the open asks of
the task's spend read beside it. Each member is what its own read answers, the milestone, docs and faults narrowed to the
fields the task view draws."""

from datetime import datetime

from pydantic import Field

from starpulse.contracts.api._base import _Api
from starpulse.contracts.api.dto.task_graph import GraphMove
from starpulse.contracts.api.dto.v1_tasks import SpendPhaseV1, TaskDetailV1, TaskRowV1


class TaskRecordMilestone(_Api):
    """The task's milestone: what its row and reader draw, and the specs named among the docs."""

    title: str
    description: str
    specs: list[str]


class TaskRecordDoc(_Api):
    """A doc the task or its milestone's specs name, without its body."""

    key: str = Field(..., description="The key it is filed under, such as `doc-45`.")
    title: str
    type: str


class TaskRecordFault(_Api):
    """A task actor failure that moved no task: what its line under Activity draws."""

    reason: str
    startedOn: datetime


class TaskRecordV1(_Api):
    """A task's `FULL` view with the resources its open draws beside it."""

    task: TaskDetailV1
    rows: list[TaskRowV1] = Field(
        ..., description="Its row on each machine but the Board's, each with its whole trail."
    )
    moves: list[GraphMove] = Field(..., description="The verdict on each column it may move to, judged now.")
    spend: list[SpendPhaseV1] | None = Field(None, description="Never sent: ask `GET /api/v1/tasks/{id}/spend`.")
    milestone: TaskRecordMilestone | None = Field(..., description="Null when it names none the board holds.")
    docs: list[TaskRecordDoc] = Field(
        ..., description="The docs named by its milestone's specs, then by its documentation, each once."
    )
    faults: list[TaskRecordFault] = Field(
        ..., description="Each task actor failure on it that moved no task, oldest first."
    )
