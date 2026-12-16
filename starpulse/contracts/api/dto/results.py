"""The bodies a write route answers with when it succeeds."""

from typing import Literal

from pydantic import AwareDatetime, Field, SerializeAsAny

from starpulse.contracts.api._base import _Api
from starpulse.contracts.api.dto.errors import (
    ApiError,
    BadRequest,
    Conflict,
    NotFound,
    NotLive,
    SkillConflict,
    SkillRefusal,
    StaleEdit,
    Unprocessable,
)


class Edited(_Api):
    """An edit's answer: `advice` is what the board tells the mover about the task now it is edited, when it has any;
    `warnings` are the lane rules an operator's move broke and landed."""

    task: str
    changed: list[str]
    advice: str = ""
    warnings: list[str] | None = None


class Archived(_Api):
    """A task archive's answer: `requested` when an agent's archive of an open task only recorded the request."""

    task: str
    requested: bool


class Restored(_Api):
    task: str


class Retired(_Api):
    task: str


class Completed(_Api):
    task: str


class Reopened(_Api):
    task: str


class Dispatched(_Api):
    task: str
    session: str


class Parked(_Api):
    # `to` is the lane the task actor is asked to move the task to, not one the task is in
    task: str
    to: str


class FreezeRequested(_Api):
    # the task actor carries the request out, or answers it with a comment: the task is not yet frozen or unfrozen
    task: str
    request: Literal["freeze", "unfreeze"]


class Created(_Api):
    """A create's answer: the new `task`, with what the create asked for beside it that could not be done."""

    task: str
    unblocked: dict[str, str] | None = Field(
        None, description="Each task `blocks` named that was not made to wait, and why."
    )
    unheld: str | None = Field(
        None, description="Why a `claim` did not reach the task actor: the task is filed and no session holds it."
    )


class TasksBatched(_Api):
    """A task batch's answer: for each create and each patch, in order, what its single route would answer."""

    # `SerializeAsAny`: an item refused by a cause class keeps that cause's fields
    creates: list[SerializeAsAny[Created | ApiError]]
    patches: list[
        SerializeAsAny[
            Edited
            | Archived
            | Dispatched
            | Parked
            | FreezeRequested
            | Restored
            | Retired
            | Completed
            | Reopened
            | StaleEdit
            | NotLive
            | SkillRefusal
            | ApiError
        ]
    ]


class MachineAccepted(_Api):
    """`POST /api/machines` and `PUT /api/machines/{name}`: the write was taken, and the `hash` to send as the next write's `base`."""

    accepted: bool
    hash: str


class MachineRetired(_Api):
    machine: str


class MachinesBatched(_Api):
    """A machine batch's answer: for each op, in order, what its single route would answer."""

    results: list[SerializeAsAny[MachineAccepted | MachineRetired | NotFound | Conflict | Unprocessable]]


class Started(_Api):
    task: str
    at: AwareDatetime


class Restarted(_Api):
    task: str
    session: str = Field(description="The id of the session stopped and resumed.")
    checkpoint: str = Field(description="The id the checkpoint comment on the task opens with.")
    cwd: str = Field(description="The directory the session resumed in.")


class Accepted(_Api):
    accepted: bool
    id: str | None = Field(
        None, description="The UUID of the item a doc or milestone write took; the key until one is stamped."
    )
    key: str | None = Field(None, description="The key that item is filed under.")
    deprecated: str | None = None


#: What one op of a doc or milestone batch answers: what its single route would.
_ItemWritten = Accepted | SkillRefusal | BadRequest | StaleEdit | SkillConflict | Conflict | NotFound | Unprocessable


class DocsBatched(_Api):
    """A doc batch's answer: for each op, in order, what its single route would answer."""

    results: list[SerializeAsAny[_ItemWritten]]


class MilestonesBatched(_Api):
    """A milestone batch's answer: for each op, in order, what its single route would answer."""

    results: list[SerializeAsAny[_ItemWritten]]
