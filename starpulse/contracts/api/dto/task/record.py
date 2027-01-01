"""The body of `GET /api/v1/tasks/{id}/record`: everything one open of a task draws but its spend, which the open asks of
the task's spend read beside it. Each member is what its own read answers, the milestone, docs and faults narrowed to the
fields the task view draws."""

from datetime import datetime

from pydantic import Field

from starpulse.contracts.api._base import _Api
from starpulse.contracts.api.dto.task.graph import GraphMove
from starpulse.contracts.api.dto.v1.tasks import TaskDetailV1, TaskRowV1
from starpulse.contracts.documents.doc_types import DocType


class TaskRecordMilestone(_Api):
    """The task's milestone: what its row and reader draw, and the specs named among the docs."""

    id: str = Field(..., description="The milestone's UUID, which identifies it.")
    key: str = Field(..., description="The key it is filed under, such as `m-3`, to show a person.")
    title: str = Field(..., description="The milestone's title.")
    description: str = Field(
        ..., description="Its own text, then its outcome, specs, decision records and retro as headed sections."
    )
    specs: list[str] = Field(..., description="The keys of the docs it owns; empty when it owns none.")


class TaskRecordDoc(_Api):
    """A doc the task or its milestone's specs name, without its body."""

    id: str = Field(..., description="The doc's UUID, which identifies it.")
    key: str = Field(..., description="The key it is filed under, such as `doc-45`, to show a person.")
    title: str = Field(..., description="The doc's title.")
    type: DocType = Field(..., description="What sort of doc it is, such as `specification`.")


class TaskRecordFault(_Api):
    """A task actor failure that moved no task: what its line under Activity draws."""

    reason: str = Field(..., description="What failed, in words.")
    startedOn: datetime = Field(..., description="When the action that failed began.")


class TaskRecordV1(_Api):
    """A task's `FULL` view with the resources its open draws beside it."""

    task: TaskDetailV1 = Field(..., description="The task itself, in the `FULL` view.")
    rows: list[TaskRowV1] = Field(
        ..., description="Its row on each machine but the Board's, each with its whole trail."
    )
    moves: list[GraphMove] = Field(..., description="The verdict on each column it may move to, judged now.")
    milestone: TaskRecordMilestone | None = Field(..., description="Null when it names none the board holds.")
    docs: list[TaskRecordDoc] = Field(
        ..., description="The docs named by its milestone's specs, then by its documentation, each once."
    )
    faults: list[TaskRecordFault] = Field(
        ..., description="Each task actor failure on it that moved no task, oldest first."
    )
