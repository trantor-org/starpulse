"""The moves of a machine as `/api/v1` takes and lists them."""

from uuid import UUID

from pydantic import AwareDatetime, ConfigDict, Field

from starpulse.contracts.api._base import RequestId, _Api, _Request
from starpulse.contracts.api.dto.requests import NonBlank
from starpulse.contracts.api.dto.v1.key_parts import OptionalKeyPartsV1
from starpulse.contracts.policies.guards import RuleBreak


class TransitionRequestV1(_Request):
    """`POST /api/v1/machines/{name}:transition`: the event to send a thing of the machine."""

    key: NonBlank = Field(description="What moves: a task's key, an alias it carries or its UUID, or a run's own id.")
    event: NonBlank = Field(description="The event to send, as the machine declares it.")
    to: NonBlank | None = Field(
        None, description="The state it should lead to: needed when the event leads to several from where the thing is."
    )
    comment: str | None = Field(
        None,
        description="Why, kept as a comment on the task; the operator's wakes the session that runs the task. A run no "
        "task holds takes none.",
    )
    requestId: RequestId = None


class TransitionV1(OptionalKeyPartsV1):
    """One move of a thing in a machine."""

    model_config = ConfigDict(populate_by_name=True)

    id: UUID | None = Field(
        description="The UUID of the recorded move's row; null while the task actor has still to make it. Output only.",
        json_schema_extra={"readOnly": True},
    )
    machine: str = Field(description="The machine it moved in.")
    key: str = Field(description="What moved: the task's key, or the run's own id.")
    taskId: UUID | None = Field(description="The task that moved; null for a run no task holds.")
    from_: str = Field(alias="from", description="The state it left.")
    to: str = Field(description="The state the move leads to.")
    event: str = Field(description="The event that moved it.")
    by: str = Field(description="The actor that sent the event.")
    occurredOn: AwareDatetime | None = Field(
        description="When it moved; null while the task actor still has to make the move."
    )
    latest: bool = Field(description="Whether this is the thing's newest move; false while it is still to be made.")
    final: bool = Field(description="Whether the machine ends in `to`.")
    warnings: list[str] = Field(description="What each rule the move broke needs; empty when it broke none.")


class AllowedTransitionV1(_Api):
    """An event a thing's machine declares from the state it is in, judged for the caller."""

    event: str = Field(description="The event to send.")
    to: str = Field(description="The state it leads to.")
    allowed: bool = Field(
        description="Whether the caller may send it now. Rules that ask about a pull request, another task, a link or the "
        "model and effort matrix are not checked, so true does not promise the move is made."
    )
    sendable: bool = Field(
        description="Whether the machine names the caller as a sender of the event. False: no change to the thing lets it."
    )
    writers: list[str] = Field(
        description="The actors the machine names as senders of the event; empty when anyone may send it."
    )
    reason: str = Field(description="Why the caller may not; empty when allowed.")
    skill: str = Field(description="The skill that produces what the refusing rule needs; empty when none.")
    warnings: list[RuleBreak] = Field(description="The rules the move breaks though the caller may still make it.")


class AllowedTransitionsV1(_Api):
    """The moves one thing of a machine has now."""

    transitions: list[AllowedTransitionV1] = Field(
        description="One for each event and state it leads to; empty when the thing can move nowhere."
    )
    nextPageToken: str = Field(description="Empty on the last page.")
    totalSize: int = Field(description="How many moves the thing has, over every page.")


class TransitionsRequestV1(_Request):
    """The query of `GET /api/v1/machines/{name}/transitions`."""

    key: NonBlank
    pageSize: int | None = Field(None, ge=1)
    pageToken: str = ""
