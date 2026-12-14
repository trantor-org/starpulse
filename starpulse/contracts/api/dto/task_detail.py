"""The body of `GET /api/tasks/{id}`: a Task's Detail, its Summary and everything it owns. It holds no Event history and
no machine path: a list that grows with every Event is a resource of its own."""

from pydantic import Field, JsonValue

from starpulse.contracts.api._base import _Api
from starpulse.contracts.api.dto.task import TaskCriterion
from starpulse.contracts.api.dto.task_graph import Creation, GraphMove, Incident, LaneStep, MachineTask, SpendSplit
from starpulse.contracts.api.dto.task_list import PullRequestCard, TaskFields
from starpulse.contracts.api.dto.transitions import SpendPhase


class PullRequestFull(PullRequestCard):
    """A pull request in full: its card fields, its body and its refs."""

    body: str
    baseRefName: str
    headRefName: str | None = None
    headRefOid: str = Field(..., description="The head commit.")


class TaskDetailRel(_Api):
    """What a Task in the Detail shape links to, keyed by relation."""

    pull_requests: list[PullRequestFull]


class TaskDetail(TaskFields):
    """A Task with everything it owns."""

    record: dict[str, JsonValue] = Field(
        ..., description="Every field the board stores, with the pull requests it cites as `pulls`: an edit's base."
    )
    criteria: list[TaskCriterion] = Field(..., description="The acceptance criteria, in order.")
    moves: list[GraphMove] = Field(..., description="The verdict on each column the task may move to, judged now.")
    spend: list[SpendPhase] | None = Field(
        ..., description="The task's tokens by phase over the last week; null on a server with no harness telemetry."
    )
    lanePath: list[LaneStep]
    planRevisions: int
    creation: Creation | None
    machineTasks: list[MachineTask] = Field(..., description="The task's rows on every machine but the board.")
    finishedRounds: dict[str, int] = Field(
        ..., description="By machine, the rounds of it the task finished; a machine with none is left out."
    )
    incident: Incident | None = Field(..., description="The incident the task owns; null for a task that owns none.")
    spendSplits: list[SpendSplit] = Field(
        ..., description="Each member split out of a batch umbrella the task is the umbrella or the new task of."
    )
    rel: TaskDetailRel
