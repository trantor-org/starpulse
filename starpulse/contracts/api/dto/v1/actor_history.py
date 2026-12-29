"""The bodies of `GET /api/v1/actor/history`, one entry for each action the task actor took."""

from datetime import datetime

from pydantic import Field

from starpulse.contracts.api._base import _Api, _Request
from starpulse.contracts.values.store_values import ActionOutcome

__all__ = ["ActorHistoryEntryV1", "ActorHistoryRequestV1", "ActorHistoryV1"]


class ActorHistoryEntryV1(_Api):
    id: str = Field(description="The entry's id.")
    taskId: str | None = Field(
        description="The task the action was for; null for an action of no task, such as a milestone's.",
        json_schema_extra={"format": "uuid"},
    )
    action: str = Field(description="What the task actor did, such as `launch`, or the fault it kept.")
    policy: str | None = Field(description="Null for an action of no policy.")
    policyVersion: int | None = Field(
        description="Which write of the policy it ran under, counting from 1; null for an action of no policy."
    )
    rule: str | None = Field(description="The policy's binding; null for an action of no policy.")
    outcome: ActionOutcome = Field(description="`waiting` until it ends.")
    reason: str | None = Field(description="Why it failed, or why it ended with nothing to do; null for neither.")
    startedOn: datetime = Field(description="When the action began.")
    endedOn: datetime | None = Field(description="When the action ended; null while it waits.")


class ActorHistoryV1(_Api):
    """A page of what the task actor did, newest first."""

    history: list[ActorHistoryEntryV1] = Field(
        description="This page's entries, newest first; empty when the filter keeps none."
    )
    nextPageToken: str = Field(description="Empty on the last page.")
    totalSize: int = Field(description="How many entries the filter keeps, over every page.")


class ActorHistoryRequestV1(_Request):
    """The query of `GET /api/v1/actor/history`, and of `GET /api/v1/actionRuns`, its older path."""

    pageSize: int | None = Field(None, ge=1)
    pageToken: str = ""
    filter: str = ""
