"""The bodies a write route answers with when it succeeds."""

from typing import Literal

from pydantic import Field

from starpulse.contracts.api._base import _Api
from starpulse.contracts.api.dto.errors import ApiError, SkillRefusal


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


class TakenOver(_Api):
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
    task: str


class Candidate(_Api):
    """An open task a duplicate search found: `status` is its lane as the search index holds it."""

    task: str
    title: str
    status: str


class DuplicatesChecked(_Api):
    """A `checkDuplicates` create's answer, which files nothing: the search's record and its open candidates."""

    duplicateSearch: str
    open: list[Candidate]


class CreatedEach(_Api):
    """A batch create's answer: each spec's new task, its duplicate check, or why it was refused, in the order the specs
    came."""

    results: list[Created | DuplicatesChecked | SkillRefusal | ApiError]


class MilestoneCreated(_Api):
    milestone: str
    id: str = Field("", description="The UUID, which never changes with its key; the key itself until one is stamped.")
    key: str = Field("", description="The key it is filed under.")


class MilestoneEdited(_Api):
    milestone: str
    id: str = Field("", description="The UUID, which never changes with its key; the key itself until one is stamped.")
    key: str = Field("", description="The key it is filed under.")
    changed: list[str]


class MilestoneArchived(_Api):
    milestone: str
    id: str = Field("", description="The UUID, which never changes with its key; the key itself until one is stamped.")
    key: str = Field("", description="The key it is filed under.")


class MachineAccepted(_Api):
    """`PUT /api/machines` and `PUT /api/machines/{name}`: the write was taken, and the `hash` of the version now active."""

    accepted: bool
    hash: str


class MachineRetired(_Api):
    machine: str


class DocCreated(_Api):
    doc: str
    id: str = Field("", description="The UUID, which never changes with its key; the key itself until one is stamped.")
    key: str = Field("", description="The key it is filed under.")


class DocEdited(_Api):
    doc: str
    id: str = Field("", description="The UUID, which never changes with its key; the key itself until one is stamped.")
    key: str = Field("", description="The key it is filed under.")
    changed: list[str]


class DocArchived(_Api):
    doc: str
    id: str = Field("", description="The UUID, which never changes with its key; the key itself until one is stamped.")
    key: str = Field("", description="The key it is filed under.")


class Started(_Api):
    task: str
    url: str
    at: float


class Accepted(_Api):
    accepted: bool
    deprecated: str | None = None
