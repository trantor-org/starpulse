"""The body each write route takes."""

from typing import Annotated, Any, Literal, Protocol, Self

from pydantic import (
    AfterValidator,
    AwareDatetime,
    Field,
    NonNegativeInt,
    StringConstraints,
    ValidationInfo,
    field_validator,
    model_validator,
)
from pydantic.json_schema import SkipJsonSchema

from starpulse.contracts.adapters import MAX_CITES, REF_PATTERN
from starpulse.contracts.api._base import _Request
from starpulse.contracts.api.dto import legacy_ask, legacy_brief
from starpulse.contracts.api.dto.harnesses import HarnessBodyRequest
from starpulse.contracts.api.dto.machine_definition import MachineRecord
from starpulse.contracts.api.dto.task_fields import DocLink, EditBase, TaskChanges, TaskEditsV1, Title, check_proof
from starpulse.contracts.classification import Effort, Kind, Model, Priority, Size, TaskType, refuse_shape
from starpulse.contracts.doc_types import TYPES
from starpulse.contracts.harness import Harness, SessionId, checked_session_ref
from starpulse.contracts.routing import Level, cause
from starpulse.contracts.store_values import Proof
from starpulse.contracts.tiers import Override

#: The details a create takes besides its title, as one text value or a list of them. A create takes every one in its
#: single write: a second write to finish a task is refused as not on the board until the next scan places the card.
CREATE_TEXT = (
    "notes",
    "priority",
    "impact",
    "urgency",
    "tier",
    "milestone",
    "status",
    "type",
    "source",
    "adrNeeded",
    "duplicateSearch",
    "duplicateResolution",
    "follows",
    "causedBy",
)
CREATE_LISTS = ("labels", "dependencies", "acceptanceCriteria", "references", "documentation", "definitionOfDone")
#: The lists whose every item must be nonblank, rather than dropped when blank.
_CREATE_NONBLANK = ("acceptanceCriteria", "definitionOfDone")


def _nonblank(value: str) -> str:
    if not value.strip():
        raise ValueError("must not be blank")
    return value


def _proven(event: str | None, info: ValidationInfo) -> str | None:
    check_proof({**info.data, "event": event})
    return event


class NewCriterion(_Request):
    """An acceptance criterion of a create that names what proves it."""

    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
    proof: Proof = Field(
        "word", description="What proves it: the agent's `word`, an `event` or the operator's `sign-off`."
    )
    machine: str | None = Field(None, description="The machine of an `event` proof.")
    event: Annotated[str | None, AfterValidator(_proven)] = Field(
        None, validate_default=True, description="The event of that machine that meets an `event` proof."
    )


def _unshaped[C: TaskEditsV1](changes: C) -> C:
    refuse_shape(changes.get("labels") or [])
    return changes


#: A patch's changes, none of which sets a `kind-` or `size-` label: the fields hold them.
PatchChanges = Annotated[TaskChanges, AfterValidator(_unshaped)]
#: `PatchChanges` as `/api/v1` takes them.
PatchChangesV1 = Annotated[TaskEditsV1, AfterValidator(_unshaped)]

#: Text a write names that must hold something: a blank name is an error, not an absent one.
NonBlank = Annotated[str, AfterValidator(_nonblank)]


class _Writer(_Request):
    """The writer a board write names: `actor` is `operator` from the page and `agent` from a session; a write naming
    neither is `anonymous`. The `session` and `harness` it names land on the change's `board:lanes` row."""

    actor: NonBlank | None = None
    session: SessionId | None = None
    harness: Harness | None = None


class TaskStartRequest(_Request):
    """`POST /api/tasks/{id}/start`: start a session for the task on `model` at `effort`; `harness` defaults to
    `claude-code`."""

    model: Model
    effort: Effort | None = None
    harness: Harness | None = None
    mode: str | None = None
    actor: NonBlank | None = None
    session: SessionId | None = None


class TaskRestartRequest(_Request):
    """`POST /api/tasks/{id}/restart`: restart the session holding the task; an empty object."""


class TaskPatchRequest(_Writer):
    """`PATCH /api/tasks/{id}`: the fields that change, each with the value the caller read in `base`.

    A field changed since `base` is refused 409. The task actor makes lane moves:

    - `dependencies`, `ask` or `startCriteria` alone, no `base`, parks on that wait, `comment` beside
      it: tasks (`TASK-N#K`: one criterion), the typed `OperatorAsk` of a park on the operator, or events;
    - `status` In Progress or Ready on a Done task, with `reason`, reopens it (with `archived: false` if archived);
      not Done: 409; cited by an open pull request: into Ready. A session asks with `move_to`: `comment`, no `reason`;
    - `archived: true` alone archives, recording `reason` when given: an agent's archive of a task not Done only asks
      the task actor, and answers `requested: true`; `archived: false` alone unarchives;
    - `completed: true` completes a Done task, `retired: true` retires a finished one to the history store;
    - `frozen: {"reason": ...}` asks to freeze in its lane, `frozen: null` to lift it: only the operator or the freezer may
      (anyone lifts an agent's freeze of a never-started task);
    - `landedBy: {"repo": ..., "number": ...}` asks to close Done as landed by another task's pull request, merged to the
      default branch, all criteria checked, else it comments;
    - `seedReopened: {"check", "commit", "pipeline"}` beside a `status` or `move_to` out of Done records the red post-merge seed that
      reopened the task as a typed event; `seedCleared: {"commit", "pipeline", "red"}` alone records the green seed that
      clears the reopen of the red seed at commit `red`;
    - `assignee` is refused: `POST /api/tasks/{id}/start` pins it.

    A session (an agent, or a caller naming no actor) writes no lane. To cut a Planned task, resume a Needs attention
    one, reopen a Done one or hand a Waiting one back to Ready it sends `move_to`, with the fields the move needs.

    A move to Done takes `reason` when the machine's `policy.close_with_reason` names the writer's role (`operator`,
    `actor`, `holder`, `non_holder` or `anyone`; naming none refuses): it skips the writers, records
    `Closed with a reason: <reason>` and `Requested by:`; the Done guard still judges it. An agent session's is a request
    the task actor carries out.
    """

    base: EditBase = Field(default_factory=EditBase)
    changes: PatchChanges = Field(default_factory=TaskChanges)
    comment: str | None = None
    request_key: str | None = Field(
        None,
        min_length=1,
        max_length=128,
        description="The client's key for this send: an edit sent again with it answers the first send's answer.",
    )
    reason: NonBlank | None = Field(
        None,
        description="Why the writer closes or reopens the task: only beside a `changes.status` move to Done, recorded "
        "on the task as `Closed with a reason: <reason>`, or from Done; or beside `changes.archived: true`, recorded as the "
        "archive's comment.",
    )
    move_to: NonBlank | None = Field(
        None,
        description="The lane the task actor is asked to move the task to: a session cuts a Planned task, resumes a Needs "
        "attention one, reopens a Done one or hands a Waiting one back to Ready. It goes with a `comment` saying why, "
        "and with no `changes.status`.",
    )

    @field_validator("changes", mode="before")
    @classmethod
    def _legacy_ask(cls, changes: Any) -> Any:
        return legacy_ask.typed(changes) if isinstance(changes, dict) and legacy_ask.accepting() else changes

    @model_validator(mode="after")
    def _one_write(self) -> TaskPatchRequest:
        changes = self.changes
        if self.move_to is not None and ("status" in changes or not (self.comment or "").strip()):
            raise ValueError("a move request names a comment and no changes.status: the task actor makes the move")
        if "assignee" in changes:
            raise ValueError(
                "a patch never changes `assignee`: `POST /api/tasks/{id}/start` pins the session it starts"
            )
        archives = changes.get("archived") is True
        if archives and "status" in changes:
            raise ValueError("an archive changes only `archived`: a task moves to Archived without a `status`")
        if self.reason is not None and "status" not in changes and not archives:
            raise ValueError("a reason goes only with a move to or from Done (name changes.status) or `archived: true`")
        alone = [
            name
            for name in ("completed", "retired", "frozen", "landedBy", "seedCleared", "archived")
            if name in changes
        ]
        beside = {"status"} if alone == ["archived"] and self.reason is not None else set()
        if alone and (self.comment or set(changes) - beside != {alone[0]}):
            reopen = "; a reopen also names `reason`" if alone == ["archived"] and "status" in changes else ""
            raise ValueError(f"{alone[0]} is changed on its own: name no other change and no comment{reopen}")
        if archives and self.reason is None and (self.actor == "agent" or (self.actor is None and self.session)):
            raise ValueError("an agent's archive names its `reason`")
        if "seedReopened" in changes and "status" not in changes and self.move_to is None:
            raise ValueError("a seed reopen goes beside the `status` or `move_to` out of Done it records")
        frozen = changes.get("frozen")
        if frozen is not None and (set(frozen) != {"reason"} or not str(frozen["reason"] or "").strip()):
            raise ValueError('a freeze names only why: changes.frozen is {"reason": ...}, or null to lift it')
        return self


class CreateSpec(_Request):
    """One task a create files: its `title` and details.

    Text is trimmed; list items are trimmed and blank ones dropped, or refused where the list must hold only text.
    `task` and `skill` are read and left unused by a create.
    """

    title: Title
    description: str = Field(
        description="The task's description as Markdown. The board's guard policy refuses one off its description "
        "template, naming the rule it broke; its `## Stop Conditions` items become the task's stop criteria.",
    )
    notes: str | None = None
    priority: Priority | None = None
    impact: Level | None = None
    urgency: Level | None = None
    tier: Override | None = None
    milestone: str | None = None
    status: str | None = None
    type: TaskType | None = None
    source: str | None = None
    adrNeeded: str | None = None
    duplicateSearch: str | None = None
    duplicateResolution: str | None = None
    follows: str | None = None
    causedBy: (
        Annotated[str, StringConstraints(strip_whitespace=True), AfterValidator(lambda value: value and cause(value))]
        | None
    ) = Field(None, description="The change that caused a bug: a task key (TASK-N) or a pull request (owner/name#N).")
    task: str | None = None
    kind: Kind = Field(description="The kind of work the task is.")
    size: Size = Field(description="The task's size in points.")
    model: Model | None = Field(
        None,
        description="The class of model the task's sessions run on. "
        "Leave it out: the board sets it from the task's kind and size.",
    )
    effort: Effort | None = Field(
        None,
        description="The effort the task's sessions run at. Leave it out: the board sets it from the task's kind and size.",
    )
    skill: str | None = None
    labels: list[str] | None = None
    dependencies: list[str] | None = None
    blocks: list[str] | None = Field(None, description="Tasks that gain the new task as a dependency.")
    acceptanceCriteria: list[str | NewCriterion] = Field(
        min_length=1,
        description="What must be true for the task to be done: at least one, each nonblank. An item is its text, proven "
        "by the agent's word, or an object naming what proves it.",
    )
    references: list[str] | None = None
    documentation: list[DocLink] | None = None
    definitionOfDone: list[str] | None = None

    @model_validator(mode="before")
    @classmethod
    def _legacy_brief(cls, data: Any) -> Any:
        if (
            isinstance(data, dict)
            and isinstance(data.get("brief"), dict)
            and "description" not in data
            and legacy_brief.accepting()
        ):
            rest = {key: value for key, value in data.items() if key != "brief"}
            return {**rest, "description": legacy_brief.description_of(data["brief"], data.get("follows"))}
        return data

    @field_validator(*CREATE_TEXT)
    @classmethod
    def _trimmed(cls, value: str | None) -> str | None:
        return None if value is None else value.strip()

    @field_validator("priority", "impact", "urgency", "tier", mode="before")
    @classmethod
    def _spelled(cls, value: object) -> object:
        """A blank is none and any case is the lower-case member, as a create has always taken them."""
        return (value.strip().lower() or None) if isinstance(value, str) else value

    @field_validator(*CREATE_LISTS, "blocks")
    @classmethod
    def _kept(cls, value: list[Any] | None, info: ValidationInfo) -> list[Any] | None:
        if value is None:
            return None
        texts = (item.strip() if isinstance(item, str) else item for item in value)  # an object's text is checked
        kept = [item for item in texts if item]
        if info.field_name == "labels":
            refuse_shape(kept)
        if info.field_name in _CREATE_NONBLANK and len(kept) != len(value):
            raise ValueError("must be a list of nonblank text")
        return kept


class CreateRequest(_Writer, CreateSpec):
    """`POST /api/tasks`: create one task in the lane `status` names or else the board's starting lane, stamped
    `created_by` with who makes it: `operator`, `<harness>:<session>`, an actor name or `anonymous`.
    """

    claim: bool = Field(
        False,
        description="File the task as held by `session`: the task actor pins that session and moves the task to In Progress.",
    )
    request_key: str | None = Field(
        None,
        min_length=1,
        max_length=128,
        description="The client's key for this send: a create sent again with it answers the first send's answer.",
    )

    @model_validator(mode="after")
    def _claim_names_its_session(self) -> CreateRequest:
        if self.claim and not self.session:
            raise ValueError("a claim names the `session` that takes the task")
        return self


#: The most items a batch list holds: its list holds the write lock while every item is judged and written.
BATCH_MAX = 25


class BatchCreate(CreateRequest):
    """One create of a batch: what `POST /api/tasks` takes, and the earlier creates of the batch it waits on."""

    dependsOnNew: list[NonNegativeInt] = Field(
        [],
        description="The positions in `creates` of the earlier new tasks this one waits on, each below its own.",
    )


class BatchPatch(TaskPatchRequest):
    """One change of a batch: what `PATCH /api/tasks/{id}` takes, for the task `task` names."""

    task: NonBlank


class _Linked(Protocol):
    dependsOnNew: list[int]


def linked_backwards[C: _Linked](creates: list[C], info: ValidationInfo) -> list[C]:
    """A batch's `creates`, each `dependsOnNew` of which names an earlier one of them, once."""
    for at, create in enumerate(creates):
        if any(position >= at for position in create.dependsOnNew):
            raise ValueError(f"{info.field_name}[{at}].dependsOnNew names a position not below its own, {at}")
        if len(set(create.dependsOnNew)) != len(create.dependsOnNew):
            raise ValueError(f"{info.field_name}[{at}].dependsOnNew names a position twice")
    return creates


def _some_write(patches: list[BatchPatch], info: ValidationInfo) -> list[BatchPatch]:
    if not (patches or info.data.get("creates", [None])):
        raise ValueError("a batch names at least one of `creates` and `patches`")
    return patches


class TaskBatchRequest(_Request):
    """`POST /api/tasks/batch`: the `creates`, filed first in one write, then the `patches`, each answered on its own."""

    creates: Annotated[list[BatchCreate], AfterValidator(linked_backwards)] = Field([], max_length=BATCH_MAX)
    patches: Annotated[list[BatchPatch], AfterValidator(_some_write)] = Field(
        [], max_length=BATCH_MAX, validate_default=True
    )
    request_key: str | None = Field(
        None,
        min_length=1,
        max_length=128,
        description="The client's key for this send: a batch sent again with it answers the first send's answer.",
    )


class MilestoneCreateRequest(_Request):
    """`POST /api/milestones`: open a milestone; only the title is required."""

    title: str
    outcome: str | None = None
    adrs: list[str] | None = None
    retro: str | None = None


class MilestoneListRequest(_Request):
    """The query of `GET /api/milestones`: the page of the open milestones from `offset`, at most `limit` of them.
    `ids`, comma-separated, keeps instead the milestones it names, in the order wanted, an archived one included."""

    offset: Annotated[int, Field(ge=0)] = 0
    limit: Annotated[int, Field(ge=1)] = 50
    ids: str | SkipJsonSchema[None] = None


class MachineListRequest(_Request):
    """The query of `GET /api/machines`: the page of the machines, by name, from `offset`, at most `limit` of them;
    `name` keeps the one machine of that name."""

    offset: Annotated[int, Field(ge=0)] = 0
    limit: Annotated[int, Field(ge=1)] = 50
    name: str | SkipJsonSchema[None] = None


class TaskListRequest(_Request):
    """The query of `GET /api/tasks`: every filter named must hold. `ids` and `state` take a comma-separated list;
    `limit=0` asks only for the total, and `cursor` is a page's `next`. With no `archived`, the list holds the Board's
    open Tasks and the Done ones it still draws, and archived ones too when `ids` names them.
    `completeTime` and `archiveTime` keep the Tasks completed or archived at or after that time, however long ago the
    Board stopped drawing them."""

    ids: str | SkipJsonSchema[None] = None
    state: str | SkipJsonSchema[None] = None
    label: str | SkipJsonSchema[None] = None
    milestone: str | SkipJsonSchema[None] = None
    assignee: str | SkipJsonSchema[None] = None
    q: str | SkipJsonSchema[None] = None
    source: str | SkipJsonSchema[None] = None
    pull: str | SkipJsonSchema[None] = None
    archived: bool | SkipJsonSchema[None] = None
    completeTime: AwareDatetime | SkipJsonSchema[None] = None
    archiveTime: AwareDatetime | SkipJsonSchema[None] = None
    limit: Annotated[int, Field(ge=0, le=250)] = 50  # past 250 rows a page misses the 50 ms budget
    cursor: str | SkipJsonSchema[None] = None


class TaskStreamRequest(TaskListRequest):
    """The query of the event stream of `GET /api/tasks`: the list's filters, and the stream position to follow from."""

    from_: Annotated[int, Field(ge=0, alias="from")]


class StreamRequest(_Request):
    """The query of `GET /api/stream`: the stream position to follow the Tasks from, and whether the sessions are sent."""

    from_: Annotated[int, Field(ge=0, alias="from")]
    sessions: bool = False


class MachineRowsRequest(_Request):
    """The query of `GET /api/machines/{name}/rows` beside its repeated `task`: `open` keeps the rows of open Tasks alone."""

    open: bool = False


class PolicyListRequest(_Request):
    """The query of `GET /api/policies`: the page of the policies, by name, from `offset`, at most `limit` of them;
    `name` keeps the one policy of that name, `on` those switched that way."""

    offset: Annotated[int, Field(ge=0)] = 0
    limit: Annotated[int, Field(ge=1)] = 50
    name: str | SkipJsonSchema[None] = None
    on: bool | SkipJsonSchema[None] = None


class SchedulerStreamRequest(_Request):
    """The query of the event stream of `GET /api/scheduler`: the stream position to follow from."""

    from_: Annotated[int, Field(ge=0, alias="from")]


class SessionListRequest(_Request):
    """The query of `GET /api/sessions`: `task` keeps one task's sessions, by key or UUID; `stream` asks for the event
    stream."""

    task: str | SkipJsonSchema[None] = None
    stream: bool = False


class CreateMachineOp(_Request):
    """A batch op doing what `POST /api/machines` does with `body`."""

    op: Literal["create"]
    body: MachineRecord


class PutMachineOp(_Request):
    """A batch op doing what `PUT /api/machines/{name}` does with `body`."""

    op: Literal["put"]
    name: str
    body: MachineRecord


class ArchiveMachineOp(_Request):
    """A batch op doing what `DELETE /api/machines/{name}` does."""

    op: Literal["archive"]
    name: str


class MachineBatchRequest(_Request):
    """`POST /api/machines/batch`: the machine writes to apply, in order."""

    ops: list[Annotated[CreateMachineOp | PutMachineOp | ArchiveMachineOp, Field(discriminator="op")]]


class JobStreamRequest(_Request):
    """The query of the event stream of `GET /api/jobs`: the stream position to follow from."""

    from_: Annotated[int, Field(ge=0, alias="from")]


class JobListRequest(_Request):
    """The query of `GET /api/jobs`: the page of the workflows the runs adapters report from `offset`, at most `limit`
    of them."""

    offset: Annotated[int, Field(ge=0)] = 0
    limit: Annotated[int, Field(ge=1)] = 50


_DOC_TYPE = f"The doc's type, one of: {', '.join(TYPES)}."


class DocDetails(_Request):
    """What a doc is filed with, its one owner included."""

    title: str
    task: str | None = Field(
        None, description="The key of the task that owns the doc, such as `TASK-12`; name this or `milestone`."
    )
    milestone: str | None = Field(
        None, description="The key of the milestone that owns the doc, such as `m-3`; name this or `task`."
    )
    type: str | None = Field(None, description=_DOC_TYPE)
    folder: str | None = None
    body: str | None = None
    extension: str | None = None

    @model_validator(mode="after")
    def _has_one_owner(self) -> Self:
        if bool(self.task) == bool(self.milestone):
            raise ValueError("a doc needs exactly one owner: name its task or its milestone")
        return self


class DocCreateRequest(DocDetails):
    """`POST /api/docs`: file a doc owned by one task (`task`, `TASK-N`) or one milestone (`milestone`, `m-N`); the title and
    one owner are required. `type` is `specification`, `guide`, `readme`, `postmortem` or `other`; `extension` (default `md`) is the file's type."""

    request_key: str | None = Field(
        None,
        min_length=1,
        max_length=128,
        description="The client's key for this send: a create sent again with it answers the first send's doc.",
    )


class DocListRequest(_Request):
    """The query of `GET /api/docs`: the page of the docs kept from `offset`, at most `limit` of them, bodies left out.
    `ids`, comma-separated, names the docs to keep in the order wanted, or `type` keeps every doc of that type, an open
    one before an archived one; name one of the two."""

    offset: Annotated[int, Field(ge=0)] = 0
    limit: Annotated[int, Field(ge=1)] = 50
    ids: str | SkipJsonSchema[None] = None
    type: str | SkipJsonSchema[None] = None


class DocBase(_Request):
    """What the writer last read of each field it patches. `folder` is the directory of the record's `path`, empty at
    the top of the docs folder."""

    title: str | None = None
    type: str | None = None
    body: str | None = None
    folder: str | None = None
    archived: bool | None = None


class DocEdits(_Request):
    """The fields an edit of a doc changes; a `folder` moves the doc there."""

    title: str | SkipJsonSchema[None] = None
    type: str | SkipJsonSchema[None] = Field(None, description=_DOC_TYPE)
    body: str | SkipJsonSchema[None] = None
    folder: str | SkipJsonSchema[None] = None


class DocFields(DocEdits):
    """The fields a patch changes. `archived: false` returns an archived doc to `folder` under the board's docs (the
    docs folder itself when absent); a `folder` on an open doc moves it there."""

    archived: Literal[False] | SkipJsonSchema[None] = None


def no_null(fields: _Request) -> None:
    """Raise for a field a patch names with null."""
    if nulled := sorted(name for name in fields.model_fields_set if getattr(fields, name) is None):
        raise ValueError(f"leave out a field to keep it, never null: {', '.join(nulled)}")


class _Patch[Base: _Request, Fields: _Request](_Request):
    base: Base
    fields: Fields

    @model_validator(mode="after")
    def _every_field_has_its_base(self) -> Self:
        no_null(self.fields)
        if missing := sorted(self.fields.model_fields_set - self.base.model_fields_set):
            raise ValueError(f"base names no value for: {', '.join(missing)}")
        return self


class DocPatchRequest(_Patch[DocBase, DocFields]):
    """`PATCH /api/docs/{id}`: write the `fields` named, if each still reads as `base` has it, so writers of different
    fields do not refuse each other."""


class MilestoneBase(_Request):
    """What the writer last read of each field it patches."""

    title: str | None = None
    outcome: str | None = None
    adrs: list[str] | None = None
    retro: str | None = None
    archived: bool | None = None


class MilestoneEdits(_Request):
    """The fields an edit of a milestone changes."""

    title: str | SkipJsonSchema[None] = None
    outcome: str | SkipJsonSchema[None] = None
    adrs: list[str] | SkipJsonSchema[None] = None
    retro: str | SkipJsonSchema[None] = None


class MilestoneFields(MilestoneEdits):
    """The fields a patch changes. `archived: false` returns an archived milestone to the open ones."""

    archived: Literal[False] | SkipJsonSchema[None] = None


class MilestonePatchRequest(_Patch[MilestoneBase, MilestoneFields]):
    """`PATCH /api/milestones/{id}`: write the `fields` named, if each still reads as `base` has it, so writers of
    different fields do not refuse each other."""


class CreateMilestoneOp(_Request):
    """A batch op doing what `POST /api/milestones` does with `body`."""

    op: Literal["create"]
    body: MilestoneCreateRequest


class PatchMilestoneOp(_Request):
    """A batch op doing what `PATCH /api/milestones/{id}` does with `body`."""

    op: Literal["patch"]
    id: str
    body: MilestonePatchRequest


class ArchiveMilestoneOp(_Request):
    """A batch op doing what `DELETE /api/milestones/{id}` does."""

    op: Literal["archive"]
    id: str


class MilestoneBatchRequest(_Request):
    """`POST /api/milestones/batch`: the milestone writes to apply, in order."""

    ops: list[Annotated[CreateMilestoneOp | PatchMilestoneOp | ArchiveMilestoneOp, Field(discriminator="op")]]


class CreateDocOp(_Request):
    """A batch op doing what `POST /api/docs` does with `body`."""

    op: Literal["create"]
    body: DocCreateRequest


class PatchDocOp(_Request):
    """A batch op doing what `PATCH /api/docs/{id}` does with `body`."""

    op: Literal["patch"]
    id: str
    body: DocPatchRequest


class ArchiveDocOp(_Request):
    """A batch op doing what `DELETE /api/docs/{id}` does."""

    op: Literal["archive"]
    id: str


class DocBatchRequest(_Request):
    """`POST /api/docs/batch`: the doc writes to apply, in order."""

    ops: list[Annotated[CreateDocOp | PatchDocOp | ArchiveDocOp, Field(discriminator="op")]]


class HarnessesRequest(_Request):
    """`PUT /api/harnesses`: the tier names in order, the selected harness and/or each harness that changes, whole, by name; a harness left
    out keeps its config, and the result must still define every tier on every harness."""

    tiers: list[NonBlank] | None = None
    selected: NonBlank | None = None
    """The harness Autopilot starts sessions on; it must name a harness that can start sessions."""
    harnesses: list[HarnessBodyRequest] | None = None


#: A reference as `contracts.adapters.REF_PATTERN` writes it.
RefText = Annotated[str, StringConstraints(pattern=REF_PATTERN)]


class IncidentRequest(_Writer):
    """`POST /api/v1/incidents` and `PUT /api/incidents`: open the incident `incident.<type>.<key>` (each a NATS subject
    token, `type` the topic) through the task actor, with `session` the finder's. The actor files the incident's owner task, or joins the one it has, and
    parks the finder's task on it; `owner` names an open task to be that owner instead. With `failingPull`, the finder's
    task is parked only while its open pull request's checks read failing.
    `failure` is what failed, the operation and its error line: the owner task states it with the finder's session and
    task, and a join comments its own.
    `cites` names the failure the finder observed, `pipeline:woodpecker:<owner/repo>:<n>` for a pipeline run and
    `test:pytest:<owner/repo>:<module path>` for a test module: the owner task holds each as a `cites` link, and a join
    adds those it lacks."""

    type: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,64}$")]
    key: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,128}$")]
    failure: NonBlank
    owner: Annotated[str, StringConstraints(strip_whitespace=True)] = ""
    failing_pull: bool = Field(False, alias="failingPull")
    cites: list[RefText] = Field([], max_length=MAX_CITES)


#: The roles a session asks for; `holds` is written only by the task actor when it makes a session holder.
LinkRole = Literal["delivers", "cites"]


class LinkAsk(_Request):
    """The data of a `link-requested` event: the session `session` of `harness` asks the task actor to link the task to the
    pull request `ref` names, or `url` turns into through the configured forge. Give exactly one of `ref` and `url`."""

    role: LinkRole
    ref: RefText | None = None
    url: str | None = None
    session: SessionId
    harness: Harness

    @field_validator("ref")
    @classmethod
    def _session_ref(cls, ref: str | None) -> str | None:
        return checked_session_ref(ref) if ref is not None and ref.startswith("session:") else ref

    @model_validator(mode="after")
    def _one_target(self) -> LinkAsk:
        if (self.ref is None) == (self.url is None):
            raise ValueError("give exactly one of ref and url")
        return self
