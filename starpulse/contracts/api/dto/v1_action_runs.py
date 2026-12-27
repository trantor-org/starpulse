"""The bodies of `GET /api/v1/actionRuns`, one run of a policy action each."""

from datetime import datetime

from pydantic import Field

from starpulse.contracts.api._base import _Api, _Request
from starpulse.contracts.values.store_values import ActionOutcome

__all__ = ["ActionRunListRequestV1", "ActionRunListV1", "ActionRunV1"]


class ActionRunV1(_Api):
    id: str
    taskId: str | None = Field(
        description="The task it ran for; null for a run of no task, such as a milestone's.",
        json_schema_extra={"format": "uuid"},
    )
    kind: str = Field(description="The action, such as `launch`.")
    policy: str | None = Field(description="Null for a run of no policy.")
    policyVersion: int | None = Field(
        description="Which write of the policy it ran under, counting from 1; null for a run of no policy."
    )
    rule: str | None = Field(description="The policy's binding; null for a run of no policy.")
    outcome: ActionOutcome = Field(description="`waiting` until it ends.")
    reason: str | None = Field(description="Why it failed, or why it ended with nothing to do.")
    startedOn: datetime
    endedOn: datetime | None


class ActionRunListV1(_Api):
    """A page of runs, newest first."""

    items: list[ActionRunV1]
    nextPageToken: str
    totalSize: int


class ActionRunListRequestV1(_Request):
    """The query of `GET /api/v1/actionRuns`."""

    pageSize: int | None = Field(None, ge=1)
    pageToken: str = ""
    filter: str = ""
