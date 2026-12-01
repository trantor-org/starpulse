"""The payload of each Event a Task's History takes, by Event type: the event store refuses one that breaks it."""

from typing import Any, Literal, NotRequired, TypedDict

from pydantic import ConfigDict, JsonValue, StrictBool, with_config

from starpulse.contracts.classification import Kind, Mode, Size
from starpulse.contracts.routing import Level
from starpulse.contracts.tiers import Tier

__all__ = ["PAYLOADS", "FrozenEdit", "MemberKindSize", "TaskFields"]

_STRICT = ConfigDict(extra="forbid")


class FrozenEdit(TypedDict, total=False):
    """Who froze the task, when and why."""

    __pydantic_config__ = _STRICT  # type: ignore[misc]  # pydantic reads it off a TypedDict
    by: str | None
    at: str | float | None
    reason: str | None


class MemberKindSize(TypedDict):
    """One batch member's kind and size, each without its label prefix."""

    __pydantic_config__ = _STRICT  # type: ignore[misc]
    kind: str
    size: str


class Meta(TypedDict, total=False):
    """The `meta` keys a Task's History holds; None removes a key."""

    __pydantic_config__ = _STRICT  # type: ignore[misc]
    profile: str | None
    impact: str | None
    urgency: str | None
    tier: str | None
    start_criteria: list[dict[str, JsonValue]] | None
    source: str | None
    needsAttention: str | None
    follows: str | None
    adrNeeded: str | None
    duplicateSearch: str | None
    duplicateResolution: str | None
    dependencyNeeds: list[str] | None
    actorMemory: dict[str, JsonValue] | None
    members: dict[str, MemberKindSize] | None
    createdBy: str | None
    aliases: list[str] | None
    uuid: str | None
    uuids: dict[str, str | None] | None
    frozen: FrozenEdit | None


class Criterion(TypedDict):
    """One criterion as the History keeps it, tagged with its list."""

    __pydantic_config__ = _STRICT  # type: ignore[misc]
    kind: Literal["ac", "dod"]
    n: int
    text: str
    checked: StrictBool
    evidence: str


class Comment(TypedDict):
    """One comment as the History keeps it; `created` is the stamp its task file showed."""

    __pydantic_config__ = _STRICT  # type: ignore[misc]
    at: float
    actor: str
    text: str
    created: NotRequired[str]


class TaskFields(TypedDict, total=False):
    """The Task fields a `TaskCreated` or `TaskImported` holds and a `FieldsEdited` changes, by the fold's names."""

    __pydantic_config__ = _STRICT  # type: ignore[misc]
    title: str
    type: str
    state: str
    priority: str
    milestone: str
    description: str
    plan: str
    notes: str
    final_summary: str
    labels: list[str]
    dependencies: list[str]
    references: list[str]
    documentation: list[str]
    modified_files: list[str]
    assignee: str
    archived: StrictBool
    kind: Kind | None
    size: Size | None
    mode: Mode | None
    profile: str | None
    impact: Level | None
    urgency: Level | None
    tier: Tier | None
    source: str | None
    follows: str | None
    created_by: str | None
    frozen: FrozenEdit | None
    adr_needed: str
    duplicate_search: str
    duplicate_resolution: str
    dependency_needs: list[str]
    actor_memory: dict[str, JsonValue]
    members: dict[str, JsonValue]
    aliases: list[str]
    uuid: str
    meta: Meta
    criteria: list[Criterion]
    comments: list[Comment]


class FieldsEdited(TypedDict, total=False):
    __pydantic_config__ = _STRICT  # type: ignore[misc]
    changes: TaskFields
    meta: Meta
    imported: StrictBool


class CriterionAdded(TypedDict):
    __pydantic_config__ = _STRICT  # type: ignore[misc]
    kind: Literal["ac", "dod"]
    text: str


class CriterionChecked(TypedDict):
    __pydantic_config__ = _STRICT  # type: ignore[misc]
    kind: Literal["ac", "dod"]
    n: int
    checked: StrictBool
    evidence: NotRequired[str]


class CommentAdded(TypedDict):
    __pydantic_config__ = _STRICT  # type: ignore[misc]
    text: str


class Claimed(TypedDict):
    __pydantic_config__ = _STRICT  # type: ignore[misc]
    assignee: str


class ReleasedLapse(TypedDict):
    """A claim's lapse names the session, when it last renewed and the ttl it lapsed under, all together."""

    __pydantic_config__ = _STRICT  # type: ignore[misc]
    session: str
    last_renewal: float
    ttl: float


class ClaimRefused(TypedDict, total=False):
    __pydantic_config__ = _STRICT  # type: ignore[misc]
    holder: str


class PlanRevised(TypedDict):
    __pydantic_config__ = _STRICT  # type: ignore[misc]
    ordinal: int
    reason: str


Transitioned = with_config(_STRICT)(
    TypedDict("Transitioned", {"from": str, "to": str, "imported": NotRequired[StrictBool]})
)


class Remapped(TypedDict):
    __pydantic_config__ = _STRICT  # type: ignore[misc]
    mapping: dict[str, str]


class Empty(TypedDict):
    __pydantic_config__ = _STRICT  # type: ignore[misc]


#: A release is empty, or a lapse that names its whole shape: the fold reads all three of a lapse's fields.
Released = Empty | ReleasedLapse


class TaskKeyed(TypedDict):
    __pydantic_config__ = _STRICT  # type: ignore[misc]
    key: str


class Migrated(TypedDict):
    __pydantic_config__ = _STRICT  # type: ignore[misc]
    step: str


#: Each task Event type's payload model.
PAYLOADS: dict[str, Any] = {
    "TaskCreated": TaskFields,
    "TaskImported": TaskFields,
    "FieldsEdited": FieldsEdited,
    "TaskKeyed": TaskKeyed,
    "CriterionAdded": CriterionAdded,
    "CriterionChecked": CriterionChecked,
    "CommentAdded": CommentAdded,
    "Claimed": Claimed,
    "Released": Released,
    "ClaimRefused": ClaimRefused,
    "PlanRevised": PlanRevised,
    "TaskFrozen": FrozenEdit,
    "TaskUnfrozen": FrozenEdit,
    "Transitioned": Transitioned,
    "Remapped": Remapped,
    "Archived": Empty,
    "Rehydrated": Empty,
    "Migrated": Migrated,
}
