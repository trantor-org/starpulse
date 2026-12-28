"""The bodies a write route answers with when it succeeds."""

from typing import Literal

from pydantic import AwareDatetime, Field

from starpulse.contracts.api._base import _Api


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
    """A create's answer: the new `task`, where it goes when it was filed Ready on unfinished work, and what the create
    asked for beside it that could not be done."""

    task: str
    lane: str | None = Field(
        None,
        description="The lane the task actor moves a task filed Ready on unfinished work to; null when it moves none.",
    )
    waitsOn: list[str] | None = Field(
        None, description="The unfinished dependencies it waits on there; null when it waits on none."
    )
    unblocked: dict[str, str] | None = Field(
        None, description="Each task `blocks` named that was not made to wait, and why; null when there is none."
    )
    unheld: str | None = Field(
        None,
        description="Why a `claim` did not reach the task actor: the task is filed and no session holds it. Null when "
        "it did, or none was made.",
    )


class MachineAccepted(_Api):
    """`POST /api/v1/machines` and `PATCH /api/v1/machines/{name}`: the write was taken, and the `hash` to send as the next write's `base`."""

    accepted: bool
    hash: str


class MachineRetired(_Api):
    machine: str


class Started(_Api):
    task: str
    at: AwareDatetime


class Accepted(_Api):
    accepted: bool = Field(description="Always true: a request that is not taken is answered with an error.")
    id: str | None = Field(
        None,
        description="The UUID of the item a doc or milestone write took; the key until one is stamped. Null for any "
        "other write.",
    )
    key: str | None = Field(None, description="The key that item is filed under; null for any other write.")
    deprecated: str | None = Field(None, description="Never filled: no answer holds it.")


#: What one op of a doc or milestone batch answers: what its single route would.
