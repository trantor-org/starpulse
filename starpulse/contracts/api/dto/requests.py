"""The body each write route takes."""

from functools import partial
from typing import Annotated, Any, Literal, Protocol, Self

from pydantic import (
    AfterValidator,
    Field,
    StringConstraints,
    ValidationInfo,
    field_validator,
    model_validator,
)
from pydantic.json_schema import SkipJsonSchema

from starpulse.contracts.api._base import CustomField, RequestId, _Request, board_value
from starpulse.contracts.api.dto import legacy_ask, legacy_brief
from starpulse.contracts.api.dto.harnesses import HarnessBodyRequest
from starpulse.contracts.api.dto.task.fields import (
    DocLink,
    Kind,
    Status,
    TaskChanges,
    TaskEditsV1,
    Title,
    Type,
    check_proof,
)
from starpulse.contracts.api.dto.task.relations import Relations, TaskRelationInputV1
from starpulse.contracts.documents.doc_types import WRITTEN
from starpulse.contracts.events.adapter_records import MAX_CITES, REF_PATTERN
from starpulse.contracts.requests.writer import agent_writer
from starpulse.contracts.sessions.harness import Harness, SessionId, checked_session_ref
from starpulse.contracts.tasks.classification import CHECKED, Effort, Model, Priority, Size, refuse_shape
from starpulse.contracts.tasks.routing import Level
from starpulse.contracts.tasks.source import SourceWrite
from starpulse.contracts.tasks.tiers import Override
from starpulse.contracts.values.spelling import spelled
from starpulse.contracts.values.store_values import START_MODES, LinkRole, Proof
from starpulse.contracts.values.task_values import ProofKind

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
        ProofKind.WORD, description="What proves it: the agent's `word`, an `event` or the operator's `sign-off`."
    )
    machine: str | None = Field(None, description="The machine of an `event` proof; null for any other proof.")
    event: Annotated[str | None, AfterValidator(_proven)] = Field(
        None,
        validate_default=True,
        description="The event of that machine that meets an `event` proof; null for any other proof.",
    )


def _unshaped[C: TaskEditsV1](changes: C) -> C:
    if labels := changes.get("labels"):
        changes["labels"] = [kept for label in labels if (kept := label.strip())]
        refuse_shape(changes["labels"])
    return changes


#: A patch's changes, its labels trimmed as a create's are, none a `kind-` or `size-` one: the fields hold them.
PatchChanges = Annotated[TaskChanges, AfterValidator(_unshaped)]
#: `PatchChanges` as `/api/v1` takes them.
PatchChangesV1 = Annotated[TaskEditsV1, AfterValidator(_unshaped)]

#: Text a write names that must hold something: a blank name is an error, not an absent one.
NonBlank = Annotated[str, AfterValidator(_nonblank)]


class _Writer(_Request):
    """The writer a board write names: `actor` is `operator` from the page and `agent` from a session, or
    `quoted-by-agent` on a session's comment that records a person's words; a write naming no one is the operator's. An
    agent key names the writer over all of these. The
    `session` and `harness` it names land on the change's `board:lanes` row."""

    actor: NonBlank | None = None
    session: SessionId | None = None
    harness: Harness | Literal["claude-cloud"] | None = None


class TaskStartRequest(_Request):
    """`POST /api/v1/tasks/{id}:start`: start a session for the task on `model` at `effort`, and with neither, on those of
    the session it replaces, else the task's kind and size default; with no `harness`, on that of the task's last session,
    else the selected one. `reason` is why that pair was chosen, kept on the session."""

    model: Model | None = None
    reason: NonBlank | None = None
    effort: Effort | None = None
    harness: Harness | None = None
    mode: Annotated[str, AfterValidator(partial(spelled, declared=START_MODES))] | None = None
    actor: NonBlank | None = None
    session: SessionId | None = None
    requestId: RequestId = None


class SessionChangeProfileRequest(_Request):
    """`POST /api/v1/sessions/{id}:changeProfile`: restart a holding session on another tier or effort, naming at least
    one; the other stays. `reason` is why, `unspecified` when left out."""

    model: Model | None = None
    effort: Effort | None = None
    reason: NonBlank | None = None
    requestId: RequestId = None

    @model_validator(mode="after")
    def _named(self) -> Self:
        if not (self.model or self.effort):
            raise ValueError("name a model, an effort or both")
        return self


class TaskRestartRequest(_Request):
    """`POST /api/v1/tasks/{id}:restart`: restart the session holding the task; an empty object, but for its key."""

    requestId: RequestId = None


class TaskFinishPhaseRequest(_Request):
    """`POST /api/v1/tasks/{id}:finishPhase`: end the phase the task is in with the outcome the phase declares."""

    phase: NonBlank
    outcome: NonBlank
    requestId: RequestId = None


class TaskPatchRequest(_Writer):
    """What a task edit changes; `TaskPatchRequestV1` is what a route takes.

    The task actor makes lane moves:

    - `dependencies`, `ask` or `startCriteria` alone, no `etag`, parks on that wait, `comment` beside
      it: tasks (`TASK-N#K`: one criterion), the typed `OperatorAsk` of a park on the operator, or events;
    - `status` In Progress or Ready on a Done task, with `reason`, reopens it (with `archived: false` if archived);
      not Done: 409; cited by an open pull request: into Ready. A session asks with `move_to`: `comment`, no `reason`;
    - `archived: true` alone archives a task not Done (Done: 409), recording `reason` when given: an agent's archive only
      asks the task actor, and answers `requested: true`; `archived: false` alone unarchives;
    - `frozen: {"reason": ...}` asks to freeze in its lane, `frozen: null` to lift it: only the operator or the freezer may
      (anyone lifts an agent's freeze of a never-started task);
    - `assignee` is refused: `POST /api/v1/tasks/{id}:start` pins it.

    A session (an agent, or a caller naming no actor) writes no lane. To cut a Planned task, resume a Needs attention
    one, reopen a Done one or hand a Waiting one back to Ready it sends `move_to`, with the fields the move needs.

    A move to Done takes `reason` when the machine's `policy.close_with_reason` names the writer's role (`operator`,
    `actor`, `holder`, `non_holder` or `anyone`; naming none refuses): it skips the writers, records
    `Closed with a reason: <reason>` and `Requested by:`; the Done guard still judges it. An agent session's is a request
    the task actor carries out.
    """

    etag: str | None = Field(
        None,
        description=(
            "The etag the caller read; 409 ABORTED when the record changed since. A field edit must send it (400 "
            "without it). None is needed for `appendNotes`, `answer`, `approve`, `approvals`, `frozen`, "
            "`archived`, a `comment` with no `changes`, or a wait "
            "(`dependencies`, `ask` or `startCriteria`) named alone, which parks the task on it."
        ),
    )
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
    move_to: Annotated[NonBlank, board_value("status")] | None = Field(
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
                "a patch never changes `assignee`: `POST /api/v1/tasks/{id}:start` pins the session it starts"
            )
        archives = changes.get("archived") is True
        if archives and "status" in changes:
            raise ValueError("an archive changes only `archived`: a task moves to Archived without a `status`")
        if self.reason is not None and "status" not in changes and not archives:
            raise ValueError("a reason goes only with a move to or from Done (name changes.status) or `archived: true`")
        alone = [name for name in ("frozen", "archived") if name in changes]
        beside = {"status"} if alone == ["archived"] and self.reason is not None else set()
        if alone and (self.comment or set(changes) - beside != {alone[0]}):
            reopen = "; a reopen also names `reason`" if alone == ["archived"] and "status" in changes else ""
            raise ValueError(f"{alone[0]} is changed on its own: name no other change and no comment{reopen}")
        if archives and self.reason is None and (self.actor == "agent" or (self.actor is None and self.session)):
            raise ValueError("an agent's archive names its `reason`")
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
    description: Annotated[str, CustomField("description")] = Field(
        description="The task's description as Markdown. One the applied validation profile refuses is not written, "
        "the refusal naming what it lacks; its `## Stop Conditions` items become the task's stop criteria.",
    )
    notes: str | None = None
    priority: Priority | None = None
    impact: Level | None = None
    urgency: Level | None = None
    tier: Override | None = None
    milestone: str | None = None
    status: Status | None = None
    type: Annotated[Type, CustomField("type")] | None = None
    source: SourceWrite = None
    relations: Relations | None = Field(
        None,
        description="What the new task follows (`FOLLOWS`) and what caused a bug (`CAUSED_BY`), at most one of each, "
        "each by the other task's UUID. For a cause that is a pull request, name the task that delivered it; when no task "
        "did, write no `CAUSED_BY` and name the pull request in the description.",
    )
    task: str | None = None
    kind: Annotated[Kind, CustomField("kind")] = Field(
        min_length=1, description="The kind of work the task is, a key of the kind list."
    )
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
    definitionOfDone: list[str] | None = Field(None, description="Each one joins `acceptanceCriteria`, once.")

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
            follows = next(
                (
                    each.get("relatedTaskId")
                    for each in data.get("relations") or ()
                    if isinstance(each, dict) and each.get("type") == "FOLLOWS"
                ),
                None,
            )
            return {**rest, "description": legacy_brief.description_of(data["brief"], follows)}
        return data

    @field_validator("relations")
    @classmethod
    def _named(cls, value: list[TaskRelationInputV1] | None) -> list[TaskRelationInputV1] | None:
        if any(each.relatedTaskId is None for each in value or ()):
            raise ValueError("a new task has no relation to clear: name relatedTaskId")
        return value

    @field_validator(*CREATE_TEXT)
    @classmethod
    def _trimmed(cls, value: str | None) -> str | None:
        return None if value is None else value.strip()

    @field_validator("priority", "impact", "urgency", "tier", mode="before")
    @classmethod
    def _spelled(cls, value: object, info: ValidationInfo) -> object:
        # the padding goes first, since it is no part of a spelling; a blank is none, as a create has always taken it
        if not isinstance(value, str):
            return value
        return spelled(value.strip(), CHECKED[str(info.field_name)]) or None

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
    """`POST /api/v1/tasks`: create one task in the lane `status` names or else the board's starting lane, stamped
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
        if self.claim and not (self.session or agent_writer()):  # an agent's key names it
            raise ValueError("a claim names the `session` that takes the task")
        return self


#: The most items a batch list holds: its list holds the write lock while every item is judged and written.
BATCH_MAX = 25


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


class MilestoneCreateRequest(_Request):
    """`POST /api/v1/milestones`: open a milestone; only the title is required."""

    title: str
    outcome: str | None = None
    adrs: list[str] | None = None
    retro: str | None = None


class StreamRequest(_Request):
    """The query of `GET /api/v1/stream`: the stream position to follow the Tasks from, and whether the sessions and the
    accounts are sent."""

    from_: Annotated[int, Field(ge=0, alias="from")]
    sessions: bool = False
    accounts: bool = False


class SchedulerStreamRequest(_Request):
    """The query of the event stream of `GET /api/v1/scheduler`: the stream position to follow from."""

    from_: Annotated[int, Field(ge=0, alias="from")]


_DOC_TYPE = f"The doc's type, one of: {', '.join(WRITTEN)}."
_DocType = Annotated[str, AfterValidator(partial(spelled, declared=WRITTEN))]


class DocDetails(_Request):
    """What a doc is filed with, its one owner included."""

    title: str
    task: str | None = Field(
        None, description="The key of the task that owns the doc, such as `TASK-12`; name this or `milestone`."
    )
    milestone: str | None = Field(
        None, description="The key of the milestone that owns the doc, such as `m-3`; name this or `task`."
    )
    type: _DocType | None = Field(None, description=_DOC_TYPE)
    folder: str | None = None
    body: str | None = None
    extension: str | None = None

    @model_validator(mode="after")
    def _has_one_owner(self) -> Self:
        if bool(self.task) == bool(self.milestone):
            raise ValueError("a doc needs exactly one owner: name its task or its milestone")
        return self


class DocCreateRequest(DocDetails):
    """`POST /api/v1/docs`: file a doc owned by one task (`task`, `TASK-N`) or one milestone (`milestone`, `m-N`); the title and
    one owner are required. `type` is `specification`, `postmortem` or `other`; `extension` (default `md`) is the file's type."""

    request_key: str | None = Field(
        None,
        min_length=1,
        max_length=128,
        description="The client's key for this send: a create sent again with it answers the first send's doc.",
    )


class DocEdits(_Request):
    """The fields an edit of a doc changes; a `folder` moves the doc there."""

    title: str | SkipJsonSchema[None] = None
    type: _DocType | SkipJsonSchema[None] = Field(None, description=_DOC_TYPE)
    body: str | SkipJsonSchema[None] = None
    folder: str | SkipJsonSchema[None] = None


def no_null(fields: _Request) -> None:
    """Raise for a field a patch names with null."""
    if nulled := sorted(name for name in fields.model_fields_set if getattr(fields, name) is None):
        raise ValueError(f"leave out a field to keep it, never null: {', '.join(nulled)}")


class MilestoneEdits(_Request):
    """The fields an edit of a milestone changes."""

    title: str | SkipJsonSchema[None] = None
    outcome: str | SkipJsonSchema[None] = None
    adrs: list[str] | SkipJsonSchema[None] = None
    retro: str | SkipJsonSchema[None] = None


class HarnessesRequest(_Request):
    """`PATCH /api/v1/harnesses`: the tier names in order, the selected harness and/or each harness that changes, whole, by name; a harness left
    out keeps its config, and the result must still define every tier on every harness."""

    tiers: list[NonBlank] | None = None
    selected: NonBlank | None = None
    """The harness Autopilot starts sessions on; it must name a harness that can start sessions."""
    harnesses: list[HarnessBodyRequest] | None = None


#: A reference as `contracts.events.adapter_records.REF_PATTERN` writes it.
RefText = Annotated[str, StringConstraints(pattern=REF_PATTERN)]


class IncidentRequest(_Writer):
    """`POST /api/v1/incidents`: open the incident `incident.<type>.<key>` (each a NATS subject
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
    requestId: RequestId = None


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
