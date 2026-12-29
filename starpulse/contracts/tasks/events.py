"""The payload of each Event a Task's History takes, by Event type: the event store refuses one that breaks it."""

import re
from datetime import datetime
from typing import Annotated, Any, Literal, NotRequired, TypedDict

from pydantic import AfterValidator, ConfigDict, Field, JsonValue, StrictBool, StringConstraints, with_config

from starpulse.contracts.tasks.classification import Effort, Model, Size
from starpulse.contracts.tasks.lens_note import LensNote
from starpulse.contracts.tasks.operator_ask import AnswerChoice, OperatorAsk, StuckMark
from starpulse.contracts.tasks.risk import Risk
from starpulse.contracts.tasks.routing import Level
from starpulse.contracts.values.store_values import CriterionKind, Proof
from starpulse.contracts.values.task_values import CriteriaKind, Gate

__all__ = [
    "PAYLOADS",
    "DependencyMark",
    "FrozenEdit",
    "FrozenRequest",
    "StartCriteria",
    "StartCriterion",
    "TaskFields",
]

_STRICT = ConfigDict(extra="forbid")


class FrozenEdit(TypedDict, total=False):
    """Who froze the task, when and why."""

    __pydantic_config__ = _STRICT  # type: ignore[misc]  # pydantic reads it off a TypedDict
    by: str | None
    at: str | float | None
    reason: str | None


@with_config(_STRICT)
class FrozenRequest(TypedDict, total=False):
    """What a freeze request names: why. Who and when the task actor records."""

    reason: str | None


class DependencyMark(TypedDict):
    """What tells one of a task's dependencies from a plain one: an incident's park, with the incident's source."""

    __pydantic_config__ = _STRICT  # type: ignore[misc]  # ty: ignore[invalid-typed-dict-statement]
    kind: Literal["incident"]
    source: str


class Meta(TypedDict, total=False):
    """The `meta` keys an older Event holds: each is a Task field now, which the fold reads it as. A new Event writes none."""

    __pydantic_config__ = _STRICT  # type: ignore[misc]
    profile: str | None
    impact: str | None
    urgency: str | None
    tier: str | None
    source: str | None
    needsAttention: str | None
    follows: str | None
    adrNeeded: str | None
    duplicateSearch: str | None
    duplicateResolution: str | None
    dependencyNeeds: list[str] | None
    actorMemory: dict[str, JsonValue] | None
    createdBy: str | None
    aliases: list[str] | None
    uuid: str | None
    uuids: dict[str, str | None] | None
    frozen: FrozenEdit | None


def _expected(text: str) -> str:
    datetime.fromisoformat(text)
    return text


class StartCriterion(TypedDict):
    """One criterion in the `start_criteria` field. `kind` is its condition type: an `event` subject a Waiting task waits
    on, the `operator_answer` to the question in `subject` (`met` once the answer is recorded, `evidence` its line), a
    `past_answer` an earlier ask's answered question, a `check` an agent judges, a `milestone` key whose other tasks, one
    at least, a Waiting task waits on to be Done or Archived, a `pushback` on a Review task, `subject` the resolution
    its holder declared, or a `rejected_finding`, a review finding in `subject` rejected `by` someone for the reason in
    `evidence`. `gate` is `start` (the default) or `stop`, a condition on which the work stops."""

    __pydantic_config__ = _STRICT  # type: ignore[misc]
    id: Annotated[
        str,
        StringConstraints(min_length=1, max_length=200),
        Field(description="What tells it from the task's other criteria."),
    ]
    kind: Annotated[
        Literal[
            CriteriaKind.EVENT,
            CriteriaKind.OPERATOR_ANSWER,
            CriteriaKind.PAST_ANSWER,
            CriteriaKind.CHECK,
            CriteriaKind.PUSHBACK,
            CriteriaKind.MILESTONE,
            CriteriaKind.REJECTED_FINDING,
        ],
        Field(description="What sort of condition it is, which says how `subject` reads."),
    ]
    gate: NotRequired[
        Annotated[
            Literal[Gate.START, Gate.STOP],
            Field(description="`start` when the work waits for it, `stop` when the work stops on it; absent: `start`."),
        ]
    ]
    subject: Annotated[
        str, Field(description="What it is about: an event, a question, a check, a milestone or a finding, by `kind`.")
    ]
    met: NotRequired[Annotated[StrictBool, Field(description="Whether it holds; absent until it does.")]]
    evidence: NotRequired[Annotated[str, Field(description="What met it, or why a finding was rejected.")]]
    session: NotRequired[Annotated[str, Field(description="The session that asked an answered question.")]]
    words: NotRequired[Annotated[str, Field(description="The operator's answer, in their words.")]]
    harness: NotRequired[
        Annotated[
            str,
            Field(description="The harness of the request that recorded the answer, empty for none kept."),
        ]
    ]
    choice: NotRequired[Annotated[AnswerChoice, Field(description="What that answer chose.")]]
    by: NotRequired[Annotated[str, Field(description="Who rejected a `rejected_finding`.")]]
    ask: NotRequired[
        Annotated[
            OperatorAsk | str,
            Field(description="The ask whose question it holds; text on one written before asks were stored in parts."),
        ]
    ]
    commit: NotRequired[
        Annotated[
            str,
            StringConstraints(pattern=re.compile(r"^(?:[0-9a-f]{7,40}|[A-Za-z]+-\d+(?:\.\d+)*)$")),
            Field(description="The commit whose deploy the event confirms: a SHA, or a task key for its merge commit."),
        ]
    ]
    acceptMet: NotRequired[
        Annotated[StrictBool, Field(description="Whether an event already heard when the task parks meets it.")]
    ]
    expectBy: NotRequired[
        Annotated[str, AfterValidator(_expected), Field(description="When the event is expected, as ISO 8601 text.")]
    ]
    needsCommit: NotRequired[
        Annotated[StrictBool, Field(description="Whether resolving a `pushback` needs a new commit.")]
    ]
    at: NotRequired[Annotated[float, Field(description="When a `pushback` was stored, in epoch seconds.")]]


def _consistent(entries: list[StartCriterion]) -> list[StartCriterion]:
    ids = [each["id"] for each in entries]
    if len(set(ids)) != len(ids):
        raise ValueError(f"start_criteria ids repeat: {', '.join(sorted({i for i in ids if ids.count(i) > 1}))}")
    answers = (CriteriaKind.OPERATOR_ANSWER, CriteriaKind.PAST_ANSWER)
    if asked := [each["id"] for each in entries if "ask" in each and each["kind"] not in answers]:
        raise ValueError(f"start_criteria: only an answer criterion asks, not {', '.join(asked)}")
    if partial := [
        e["id"]
        for e in entries
        if e["kind"] == CriteriaKind.PUSHBACK and not ("needsCommit" in e and e["subject"].strip())
    ]:
        raise ValueError(f"start_criteria: a pushback names its resolution and needsCommit, not {', '.join(partial)}")
    return entries


StartCriteria = Annotated[list[StartCriterion], AfterValidator(_consistent)]
"""A task's Start Criteria, each id once."""


class Criterion(TypedDict):
    """One criterion as the History keeps it, tagged with its list."""

    __pydantic_config__ = _STRICT  # type: ignore[misc]
    kind: CriterionKind
    n: int
    text: str
    checked: StrictBool
    evidence: str
    #: What proves it, absent for the agent's word; an `event` proof names its machine and event.
    proof: NotRequired[Proof]
    machine: NotRequired[str]
    event: NotRequired[str]
    #: The number this item had before the edit that lists it, None for a new one; absent: its number is unchanged.
    was: NotRequired[int | None]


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
    #: Free text as an Event holds it, since the History keeps what each writer sent: the fold reads it as a type and a `Priority`.
    type: str
    state: str
    priority: str | None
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
    kind: str | None
    size: Size | None
    model: Model | None
    effort: Effort | None
    start_criteria: StartCriteria
    ask: OperatorAsk | None
    stuck: StuckMark | None
    impact: Level | None
    urgency: Level | None
    #: Free text as an Event holds it, since the History keeps `bug` and `leverage` writers sent: the fold reads it as `Override`.
    tier: str | None
    source: str | None
    follows: str | None
    created_by: str | None
    caused_by: str | None
    risks: list[Risk] | None
    lens_notes: list[LensNote] | None
    frozen: FrozenEdit | None
    adr_needed: str
    duplicate_search: str
    duplicate_resolution: str
    dependency_needs: list[str]
    dependency_kinds: dict[str, DependencyMark]
    actor_memory: dict[str, JsonValue]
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
    kind: CriterionKind
    text: str


class CriterionChecked(TypedDict):
    __pydantic_config__ = _STRICT  # type: ignore[misc]
    kind: CriterionKind
    n: int
    checked: StrictBool
    evidence: NotRequired[str]


class CommentAdded(TypedDict):
    __pydantic_config__ = _STRICT  # type: ignore[misc]
    text: str
    parkNote: NotRequired[StrictBool]  # the comment is where a park left the work and its next step


@with_config(_STRICT)
class LaneRequested(TypedDict):
    """A request the task actor carries out: `by` who made it, `reason` the words it gives and, for a move, its `lane`."""

    kind: Literal["wait", "park", "ask", "archive", "move", "freeze", "unfreeze", "landed", "close"]
    by: str
    reason: str
    lane: NotRequired[str]


@with_config(_STRICT)
class LaneRequestSettled(TypedDict):
    """The task actor answered the request of the stream version `request` and left the lane as it was."""

    request: int


@with_config(_STRICT)
class SeedReopened(TypedDict):
    """A red post-merge `check` reopened the task: the red run's `commit` and its CI `pipeline`."""

    check: str
    commit: str
    pipeline: int


@with_config(_STRICT)
class SeedCleared(TypedDict):
    """A green run's `commit` and `pipeline` cleared the reopen by the red run at commit `red`."""

    commit: str
    pipeline: int
    red: str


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
    TypedDict(
        "Transitioned",
        {
            "from": str,
            "to": str,
            "state_key": NotRequired[str],
            "imported": NotRequired[StrictBool],
            "event": NotRequired[str],
        },
    )
)


class Remapped(TypedDict):
    __pydantic_config__ = _STRICT  # type: ignore[misc]
    mapping: dict[str, str]


class Empty(TypedDict):
    __pydantic_config__ = _STRICT  # type: ignore[misc]


#: A release is empty, or a lapse that names its whole shape, as stored History holds them.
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
    "LaneRequested": LaneRequested,
    "LaneRequestSettled": LaneRequestSettled,
    "SeedReopened": SeedReopened,
    "SeedCleared": SeedCleared,
    "Transitioned": Transitioned,
    "Remapped": Remapped,
    "Archived": Empty,
    "Rehydrated": Empty,
    "Migrated": Migrated,
}
