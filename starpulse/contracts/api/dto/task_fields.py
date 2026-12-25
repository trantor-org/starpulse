"""The task fields an edit names: `base` holds each as the record reads it, `changes` as the board's writer takes it."""

import re
from collections.abc import Mapping
from typing import Annotated, Any, Literal, NotRequired, TypedDict

from pydantic import (
    AfterValidator,
    ConfigDict,
    Field,
    JsonValue,
    StrictBool,
    StringConstraints,
    ValidationInfo,
    WithJsonSchema,
    with_config,
)

from starpulse.contracts.classification import Effort, Kind, Model, Priority, Size, TaskType
from starpulse.contracts.doc_links import PATTERN, doc_link
from starpulse.contracts.operator_ask import Approval, OperatorAnswer, OperatorAsk
from starpulse.contracts.routing import Level, cause
from starpulse.contracts.store_values import Proof
from starpulse.contracts.task_events import (
    FrozenEdit,
    FrozenRequest,
    SeedCleared,
    SeedReopened,
    StartCriteria,
)
from starpulse.contracts.task_keys import native_keys
from starpulse.contracts.tiers import Override
from starpulse.contracts.tool_arguments import Checkpoint

#: One `documentation` entry: a doc id (doc-N) or a file path, never a command's JSON reply.
DocLink = Annotated[
    str,
    AfterValidator(doc_link),
    WithJsonSchema(
        {"type": "string", "pattern": PATTERN, "description": "A doc id (doc-N) or a file path, never a JSON reply"}
    ),
]


#: The task key a title may not name when the validation context gives no board's `keys`: a native board's default.
_DEFAULT_KEY = native_keys().key


def _title(value: str, info: ValidationInfo) -> str:
    keys = (info.context or {}).get("keys")
    key = keys.key if keys is not None else _DEFAULT_KEY
    if match := re.search(rf"\b(?:{key.pattern})\b", value, key.flags):
        named = match.group().rsplit("-", 1)[0].upper()
        raise ValueError(f"names no {named}-N: link a related task with a dependency")
    if re.search(r"<[\w -]+>", value):
        raise ValueError("keeps no <placeholder>: name the outcome")
    return value


#: A task title: one to 80 characters naming the outcome, with no key of the board's tasks (`<prefix>-N` on a native board,
#: else the prefix of the `keys` the validation context names) and no `<placeholder>`.
Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80), AfterValidator(_title)]


def check_proof(item: Mapping[str, Any]) -> None:
    """Refuse a criterion whose `machine` and `event` do not fit its `proof`."""
    if item.get("proof") == "event":
        if not (item.get("machine") and item.get("event")):
            raise ValueError("an `event` proof names a `machine` and one of its `event`s")
    elif item.get("machine") or item.get("event"):
        raise ValueError("only an `event` proof names a `machine` and an `event`")


@with_config(ConfigDict(extra="forbid"))
class SentEvidence(TypedDict):
    """A met criterion's evidence as a read answers it, for a write that sends the item back."""

    by: str
    at: str
    refs: NotRequired[list[str]]
    citation: NotRequired[str | None]
    words: NotRequired[str | None]


class ChecklistItem(TypedDict):
    """One acceptance criterion or definition-of-done item; an item without `n` is numbered after the highest given. An
    acceptance criterion that names no `proof` keeps the one it has, and a new one is proven by the agent's word.
    `evidence` is what a read answers of a met criterion: a write sends it back or leaves it out, and it sets nothing."""

    __pydantic_config__ = ConfigDict(extra="forbid")  # type: ignore[misc]  # pydantic reads it off a TypedDict
    text: str
    checked: StrictBool
    n: NotRequired[int]
    proof: NotRequired[Proof]
    machine: NotRequired[str | None]
    event: NotRequired[str | None]
    evidence: NotRequired[SentEvidence | None]


def _proven_item(item: ChecklistItem) -> ChecklistItem:
    check_proof(item)
    return item


class _Fields(TypedDict, total=False):
    description: str
    plan: str
    notes: str
    finalSummary: str
    assignee: str
    kind: Kind | None
    size: Size | None
    model: Model | None
    effort: Effort | None
    #: The events a Waiting task waits on, or an operator answer; an empty list clears them.
    startCriteria: StartCriteria
    #: What a park for the operator asks: what happened, the blocker, two to five options and the question.
    ask: OperatorAsk | None
    milestone: str
    source: str
    adrNeeded: str
    duplicateSearch: str
    duplicateResolution: str
    follows: str
    status: str
    labels: list[str]
    dependencies: list[str]
    dependencyNeeds: list[str]
    references: list[str]
    modifiedFiles: list[str]
    acceptanceCriteria: list[Annotated[ChecklistItem, AfterValidator(_proven_item)]]
    definitionOfDone: list[ChecklistItem]
    actorMemory: dict[str, JsonValue]


class EditBase(_Fields, total=False):
    """The value each changed field had when the caller read it, a field the record holds as it holds it: a field the
    edit does not change may be named or left out."""

    __pydantic_config__ = ConfigDict(extra="forbid")  # type: ignore[misc]
    title: str
    documentation: list[str]
    frozen: FrozenEdit | None
    type: str
    priority: str
    impact: str
    urgency: str
    tier: str
    causedBy: str


@with_config(ConfigDict(extra="forbid"))
class LandedRequest(TypedDict):
    """The pull request another task merged that landed this task's fix: its repository (`owner/name`) and number."""

    repo: Annotated[str, StringConstraints(pattern=r"^[\w.-]+/[\w.-]+$")]
    number: Annotated[int, Field(strict=True, gt=0)]


class Changes(_Fields, total=False):
    """An edit's fields by name, each as the board's writer takes it. `documentation` entries are links; `appendNotes`
    adds to the notes as they are when the write lands, `planReason` is why the plan changes and `answer` is the
    operator's answer to the stored ask: none has a base."""

    __pydantic_config__ = ConfigDict(extra="forbid")  # type: ignore[misc]
    title: Title
    documentation: list[DocLink] | None
    type: TaskType
    #: A priority, impact, urgency or tier is one of its set, or blank to clear it.
    priority: Priority | Literal[""]
    impact: Level | Literal[""]
    urgency: Level | Literal[""]
    tier: Override | Literal[""]
    #: The task or pull request that caused the task, or blank to clear it.
    causedBy: Annotated[str, AfterValidator(cause)] | Literal[""]
    appendNotes: str
    #: Where the work stands and the next step, left as a comment marked as the task's park note.
    parkNote: Checkpoint
    planReason: str
    answer: OperatorAnswer
    #: The operator's approval of a sign-off criterion, named as the page read it.
    approve: Approval
    frozen: FrozenRequest | None
    landedBy: LandedRequest
    seedReopened: SeedReopened
    seedCleared: SeedCleared


@with_config(ConfigDict(extra="forbid"))
class TaskEditsV1(Changes, total=False):
    """What a `PATCH` of a task changes under `/api/v1`: an edit's fields, and the two states it sets once, which have no
    etag. `DELETE` and `:undelete` archive and restore."""

    completed: Literal[True]
    retired: Literal[True]


@with_config(ConfigDict(extra="forbid"))
class TaskChanges(TaskEditsV1, total=False):
    """What a `PATCH` of a task changes: an edit's fields, and the three states it sets once, which have no base."""

    archived: Annotated[
        StrictBool,
        Field(
            description="true requests the archive: name `reason` beside it, and the task actor archives the task; "
            "false unarchives."
        ),
    ]
