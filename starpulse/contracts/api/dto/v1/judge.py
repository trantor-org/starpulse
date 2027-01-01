"""`POST /api/v1/tasks:judge`: a proposed write with every fact a declared rule reads about it, and what the rules say."""

from typing import Literal

from pydantic import Field, model_validator

from starpulse.contracts.api._base import _Api, _Request
from starpulse.contracts.api.dto.requests import CreateSpec, NonBlank
from starpulse.contracts.api.dto.task.fields import ProposedChanges, TaskState
from starpulse.contracts.values.pull_values import ChecksVerdict, Conflict, ProposalState
from starpulse.contracts.values.store_values import CheckVerdict, LinkRole


class ProposedPull(_Request):
    """A pull request the written task links, as a rule reads it."""

    role: LinkRole
    repo: NonBlank
    number: int = Field(ge=1)
    state: Literal[ProposalState.OPEN, ProposalState.CLOSED, ProposalState.MERGED] = ProposalState.OPEN
    draft: bool = False
    checks: Literal[ChecksVerdict.PENDING, ChecksVerdict.PASSED, ChecksVerdict.FAILED] = ChecksVerdict.PENDING
    settled: bool = Field(False, description="Whether every required check of the head has finished.")
    conflict: Literal[Conflict.UNKNOWN, Conflict.MERGEABLE, Conflict.CONFLICTED] = Conflict.UNKNOWN
    results: dict[NonBlank, Literal[CheckVerdict.PASS, CheckVerdict.FAIL, CheckVerdict.ERROR]] = Field(
        {}, description="The verdict that counts at the head of each named result, by name; one left out is missing."
    )
    threads: int = Field(0, ge=0, description="The unresolved review threads.")


class ProposedStep(_Request):
    """One step a machine recorded for the written task."""

    state: str = ""
    event: str


class TaskJudgeRequestV1(_Request):
    """A proposed create (`create`), or an edit or move (`task`, the state before, and `changes`), and the facts the
    rules read beside it. Only what the request holds is read: no stored task, link or pull request."""

    actor: NonBlank = Field(description="Who would write: `agent`, `operator` or `starpulse/task-actor`.")
    create: CreateSpec | None = None
    createdBy: str = Field(
        "",
        description="The writer a create records, `<harness>:<session>`; empty, that of an `actor` naming no session.",
    )
    task: TaskState | None = None
    changes: ProposedChanges = Field(default_factory=ProposedChanges)
    comment: str = ""
    tasks: list[TaskState] = Field([], description="The other tasks a rule reads, each with its `id` and `status`.")
    pulls: list[ProposedPull] = Field([], description="The pull requests the written task links.")
    trails: dict[str, list[ProposedStep]] = Field(
        {}, description="The steps each machine recorded for the written task, by machine name, oldest first."
    )

    @model_validator(mode="after")
    def _one_write(self) -> TaskJudgeRequestV1:
        if (self.create is None) == (self.task is None):
            raise ValueError("name a `create`, or the `task` an edit or move changes, and not both")
        if self.create is not None and (self.changes or self.comment or self.pulls or self.trails):
            raise ValueError("a create names no `changes`, `comment`, `pulls` or `trails`")
        if self.create is None and self.createdBy:
            raise ValueError("`createdBy` is a create's: an edit's is in its `task`")
        for each in [*self.tasks, *([self.task] if self.task is not None else [])]:
            if not (each.get("id") and each.get("status")):
                raise ValueError("each task state names its `id` and `status`")
        return self


class TaskVerdictV1(_Api):
    """What the board's rules say of a proposed write."""

    allowed: bool = Field(description="Whether the board's rules would let the write through.")
    reason: str = Field(description="Why the write is refused, as the write itself answers; empty when allowed.")
    rule: str = Field(description="The refusing rule's stable name; empty when no rule refuses.")
    skill: str = Field(description="The skill that satisfies the refusing rule.")
    warnings: list[str] = Field(description="The lane rules the write breaks that only warn its actor.")
