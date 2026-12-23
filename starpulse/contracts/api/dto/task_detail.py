"""The body of `GET /api/tasks/{id}`: a Task's Detail, its Summary and everything it owns. It holds no Event history and
no machine path: a list that grows with every Event is a resource of its own."""

from typing import Annotated

from pydantic import AwareDatetime, Field, GetJsonSchemaHandler, WithJsonSchema
from pydantic.json_schema import JsonSchemaValue
from pydantic_core import CoreSchema

from starpulse.contracts.api._base import _Api
from starpulse.contracts.api.dto.task import TaskCriterion
from starpulse.contracts.api.dto.task_graph import (
    GraphSessionActivity,
    Incident,
    MachineRow,
    PullRequestCard,
    StateTime,
    TaskSkill,
    Worked,
)
from starpulse.contracts.api.dto.task_list import TaskFields
from starpulse.contracts.harness import Harness, HolderId, SessionId
from starpulse.contracts.tool_arguments import Checkpoint


class PullRequest(PullRequestCard):
    """A pull request in full (Detail rel): its card plus the head and the merge."""

    headSha: str = Field(..., description="The head commit.")
    headBranch: str
    mergeCommit: Annotated[str | None, WithJsonSchema({"type": ["string", "null"]})] = None
    mergedAt: Annotated[float | None, WithJsonSchema({"type": ["number", "null"]})] = Field(
        None, description="Epoch seconds."
    )

    @classmethod
    def __get_pydantic_json_schema__(cls, core_schema: CoreSchema, handler: GetJsonSchemaHandler) -> JsonSchemaValue:
        """The card's schema by reference, with the head and merge fields beside it."""
        schema = handler(core_schema)
        whole = handler.resolve_ref_schema(schema)
        head = {
            name: {key: value for key, value in each.items() if key != "default"}
            for name, each in whole.pop("properties").items()
            if name not in PullRequestCard.model_fields
        }
        required = [name for name in whole.pop("required") if name in head]
        del whole["type"]
        whole["allOf"] = [
            # The handler protocol leaves out the generator, whose ref follows the template the caller asked for.
            handler.generate_json_schema.generate_inner(PullRequestCard.__pydantic_core_schema__),  # ty: ignore[missing-attribute]
            {"type": "object", "required": required, "properties": head},
        ]
        return schema


class SessionLink(_Api):
    """A harness session bound to a Task."""

    session: SessionId
    harness: Harness
    boundAt: AwareDatetime | None = Field(
        ..., description="When it was bound to the task; null for a binding that kept no time."
    )
    replaces: HolderId | None = Field(
        ..., description="The holder its newest dispatch replaced; null for none, or one with no session id."
    )
    model: str | None = Field(
        ..., description="The model that did most of its main-thread work; null before its telemetry named one."
    )
    effort: str | None = Field(
        ..., description="The effort that model ran at; null with no `model`, or when the harness recorded none."
    )
    reason: str | None = Field(
        ...,
        description="Why it started: `claim` for a dispatch nothing woke; what woke the task, as the events delivered to "
        "its ended session (`task.holder_resume`, `incident.ci.wedged`) or the board's cause (`released`, "
        "`holder_lost`, `host_boot`, `operator_answer`, `restart`, `usage_limit`, `policy`); null for a session the board "
        "drove no start of.",
    )


class NumberedCriterion(TaskCriterion):
    """A checklist item with the number the board gave it."""

    n: int


class TaskComment(_Api):
    """One comment on a Task."""

    n: int = Field(..., description="Its place among the task's comments, from 1.")
    at: AwareDatetime = Field(..., description="When it was written; the epoch for one that kept no time.")
    actor: str = Field(..., description="Who wrote it, empty for one that names none.")
    text: str
    parkNote: bool = Field(..., description="Whether it is where a park left the work and its next step.")


class TaskDetailRel(_Api):
    """What a Task in the Detail shape links to, keyed by relation."""

    pull_requests: list[PullRequest]
    sessions: list[SessionLink] = Field(
        ..., description="The harness sessions bound to the task, oldest binding first."
    )
    incident: Incident | None = Field(..., description="The incident the task owns; null for a task that owns none.")


class DetailMachineTask(MachineRow):
    """A machine row as the machine's rows list it: its state and step count, no trail, which grows with the task's age and is read from its own resource."""


class SeedClear(_Api):
    """The green run that cleared a seed."""

    commit: str
    pipeline: int


class TaskSeed(_Api):
    """The red post-merge run that reopened a task."""

    check: str
    commit: str
    pipeline: int
    cleared: SeedClear | None = Field(..., description="The green run that cleared it; null while it stands.")


class TaskDetail(TaskFields):
    """A Task with everything it owns."""

    sessionActivity: GraphSessionActivity | None
    phase: str | None
    substate: str | None
    skill: TaskSkill | None
    kind: str | None
    impact: str
    urgency: str
    finishedDependencies: list[str] = Field(..., description="The dependencies that are Done or archived.")
    waitingForRoom: bool | None
    worked: Worked | None
    criteria: list[NumberedCriterion] = Field(..., description="The acceptance criteria, in order.")
    definitionOfDone: list[NumberedCriterion] = Field(..., description="The definition of done, in order.")
    description: str
    notes: str
    plan: str
    finalSummary: str
    comments: list[TaskComment] = Field(..., description="Oldest first.")
    references: list[str]
    documentation: list[str]
    modifiedFiles: list[str]
    adrNeeded: str
    duplicateSearch: str
    duplicateResolution: str
    causedBy: str
    dependencyNeeds: list[str]
    seed: TaskSeed | None = Field(..., description="The red run that reopened the task; null for none. Read only.")
    checkpoint: Checkpoint | None = Field(None, description="Always null: a park's note is a comment.")
    model: str | None = Field(
        ..., description="The model the Task itself names, null for none; a list draws the board's default for those."
    )
    effort: str | None = Field(..., description="The effort the Task itself names, null for none.")
    planRevisions: int
    stateTimes: dict[str, StateTime] = Field(..., description="By lane, the closed stays the Task made there.")
    rel: TaskDetailRel
