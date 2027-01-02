"""The task fields an edit names, each as the board's writer takes it."""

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

from starpulse.contracts.api._base import CustomField, board_value
from starpulse.contracts.api.dto.task.relations import Relations
from starpulse.contracts.documents.doc_links import PATTERN, doc_link
from starpulse.contracts.requests.tool_arguments import Checkpoint
from starpulse.contracts.tasks.classification import Effort, Model, Priority, Size
from starpulse.contracts.tasks.events import FrozenRequest, StartCriteria
from starpulse.contracts.tasks.keys import native_keys
from starpulse.contracts.tasks.lens_note import LensNotes
from starpulse.contracts.tasks.operator_ask import Approval, Lift, OperatorAnswer, OperatorAsk
from starpulse.contracts.tasks.risk import Risks
from starpulse.contracts.tasks.routing import Level
from starpulse.contracts.tasks.source import SourceWrite
from starpulse.contracts.tasks.tiers import Override
from starpulse.contracts.values.store_values import Proof
from starpulse.contracts.values.task_values import ProofKind

#: One `documentation` entry: a doc id (doc-N) or a file path, never a command's JSON reply.
DocLink = Annotated[
    str,
    AfterValidator(doc_link),
    WithJsonSchema(
        {"type": "string", "pattern": PATTERN, "description": "A doc id (doc-N) or a file path, never a JSON reply"}
    ),
]


#: A lane, a task type and a task kind, each spelled as the board defines it.
Status = Annotated[str, board_value("status")]
Type = Annotated[str, board_value("type")]
Kind = Annotated[str, board_value("kind")]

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
    if item.get("proof") == ProofKind.EVENT:
        if not (item.get("machine") and item.get("event")):
            raise ValueError("an `event` proof names a `machine` and one of its `event`s")
    elif item.get("machine") or item.get("event"):
        raise ValueError("only an `event` proof names a `machine` and an `event`")


@with_config(ConfigDict(extra="forbid"))
class SentPlace(TypedDict):
    """The criterion a struck one went to: number `n` of `task`, or of the same task when that is left out. A criterion
    the same write adds takes the number after the highest it sends."""

    n: Annotated[int, Field(ge=1)]
    task: NotRequired[str | None]


@with_config(ConfigDict(extra="forbid"))
class SentEvidence(TypedDict):
    """A met or struck criterion's evidence as a read answers it, for a write that sends the item back. A write that
    checks a word criterion gives only its `words`. One that strikes a criterion gives `to`, where it went (left out for
    one dropped), and the `citation` and `words` of the operator's approval."""

    by: NotRequired[str]
    at: NotRequired[str]
    refs: NotRequired[list[str]]
    citation: NotRequired[str | None]
    words: NotRequired[str | None]
    to: NotRequired[SentPlace | None]


class ChecklistItem(TypedDict):
    """One acceptance criterion or definition-of-done item; an item without `n` is numbered after the highest given. An
    acceptance criterion that names no `proof` keeps the one it has, and a new one is proven by the agent's word.
    `evidence` is what a read answers of a met or struck criterion: a write sends it back or leaves it out. It sets only
    the `words` of a word criterion the write checks, and the `to`, `citation` and `words` of one it strikes; the board
    stamps who and when. No write deletes a criterion or rewords an open one: strike it, `~~<its text>~~ <reason>`, and
    add any new wording as a new item. Only a sign-off is reworded, or deleted by the operator. A write ignores the
    `id` a read answers."""

    __pydantic_config__ = ConfigDict(extra="forbid")  # type: ignore[misc]  # pydantic reads it off a TypedDict
    id: NotRequired[
        Annotated[
            str,
            Field(
                description="The UUID of the item's row. Output only.",
                json_schema_extra={"readOnly": True, "format": "uuid"},
            ),
        ]
    ]
    text: str
    checked: StrictBool
    n: NotRequired[int]
    proof: NotRequired[Proof]
    machine: NotRequired[str | None]
    event: NotRequired[str | None]
    evidence: NotRequired[SentEvidence | None]


def _unidentified(item: ChecklistItem) -> ChecklistItem:
    item.pop("id", None)  # a read's, which no write stores
    return item


def _proven_item(item: ChecklistItem) -> ChecklistItem:
    check_proof(_unidentified(item))
    return item


class _Fields(TypedDict, total=False):
    description: Annotated[str, CustomField("description")]
    plan: str
    notes: str
    finalSummary: str
    assignee: str
    kind: Annotated[Kind, CustomField("kind")] | None
    size: Size | None
    model: Model | None
    effort: Effort | None
    #: The events a Waiting task waits on, or an operator answer; an empty list clears them.
    startCriteria: StartCriteria
    #: What a park for the operator asks: what happened, the blocker, two to five options and the question.
    ask: OperatorAsk | None
    milestone: str
    source: SourceWrite
    #: What the task follows and what caused it. Each type named replaces the held one, a type not named stays, and an
    #: empty list clears both.
    relations: Relations
    labels: list[str]
    dependencies: list[str]
    dependencyNeeds: list[str]
    references: list[str]
    modifiedFiles: list[str]
    risks: Risks
    lensNotes: LensNotes
    acceptanceCriteria: list[Annotated[ChecklistItem, AfterValidator(_proven_item)]]
    definitionOfDone: Annotated[
        list[Annotated[ChecklistItem, AfterValidator(_unidentified)]],
        Field(description="Each one joins `acceptanceCriteria`, once."),
    ]
    actorMemory: dict[str, JsonValue]


class _Described(_Fields, total=False):
    documentation: list[DocLink] | None
    type: Annotated[Type, CustomField("type")]
    #: A priority, impact, urgency or tier is one of its set, or blank to clear it.
    priority: Priority | Literal[""]
    impact: Level | Literal[""]
    urgency: Level | Literal[""]
    tier: Override | Literal[""]


class Changes(_Described, total=False):
    """An edit's fields by name, each as the board's writer takes it. `documentation` entries are links; `appendNotes`
    adds to the notes as they are when the write lands, `planReason` is why the plan changes and `answer` is the
    operator's answer to the stored ask: none needs an etag."""

    __pydantic_config__ = ConfigDict(extra="forbid")  # type: ignore[misc]
    title: Title
    appendNotes: str
    #: Where the work stands and the next step, left as a comment marked as the task's park note.
    parkNote: Checkpoint
    planReason: str
    answer: OperatorAnswer
    #: The operator's approval of a sign-off criterion, named as the page read it.
    approve: Approval
    #: The operator's approval of several sign-off criteria in one write, each named as the page read it.
    approvals: list[Approval]
    frozen: FrozenRequest | None


@with_config(ConfigDict(extra="forbid"))
class TaskEditsV1(Changes, total=False):
    """What a `PATCH` of a task changes: an edit's fields. `DELETE` and `:undelete` archive and restore."""


class StateMove(TypedDict, total=False):
    """A task's state as a proposed write is judged over it, or as the server moves it: a caller's edit takes none and
    sends the move to the Board machine's `:transition`."""

    status: Status


@with_config(ConfigDict(extra="forbid"))
class TaskChanges(TaskEditsV1, StateMove, total=False):
    """A task write's changes: an edit's fields, the state a move sets, and `archived`, which has no etag."""

    archived: Annotated[
        StrictBool,
        Field(
            description="true requests the archive: name `reason` beside it, and the task actor archives the task; "
            "false unarchives."
        ),
    ]


@with_config(ConfigDict(extra="forbid"))
class FrozenState(TypedDict):
    """A task's freeze: who froze it, when and why."""

    by: str
    at: NotRequired[str]
    reason: str


@with_config(ConfigDict(extra="forbid"))
class ProposedStuck(TypedDict):
    """The task actor's stall mark as a caller supplies it: what the operator reads and what lifts it."""

    ask: OperatorAsk
    lifted_by: Annotated[list[Lift], Field(alias="liftedBy")]


@with_config(ConfigDict(extra="forbid"))
class TaskState(_Described, StateMove, total=False):
    """A task as a proposed write is judged over it: the fields an edit names, and those only the board sets, such as
    the task actor's stall mark (`stuck`). A field left out is empty."""

    id: str
    uuid: str
    title: str
    comments: list[str]
    stuck: ProposedStuck | None
    frozen: FrozenState | None
    createdBy: str
    aliases: list[str]
    #: Whether the task is archived; only a task a rule reads beside the written one says so.
    archived: bool


@with_config(ConfigDict(extra="forbid"))
class ProposedChanges(_Described, StateMove, total=False):
    """What a proposed edit or move changes, `stuck` being the mark the task actor sets."""

    title: Title
    appendNotes: str
    planReason: str
    answer: OperatorAnswer
    stuck: ProposedStuck | None
