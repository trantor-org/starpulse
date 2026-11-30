"""The body each write route takes."""

from datetime import date
from typing import Annotated, Literal

from pydantic.json_schema import SkipJsonSchema
from pydantic import (
    AfterValidator,
    Field,
    StrictFloat,
    StrictInt,
    StringConstraints,
    ValidationInfo,
    field_validator,
    model_validator,
)

from starpulse.contracts.api._base import _Request
from starpulse.contracts.api.dto.admin import Clock, Density, KeepHours, KeepMode, OpensOn, Scale, Theme
from starpulse.contracts.api.dto.brief import Brief
from starpulse.contracts.api.dto.harnesses import HarnessBodyRequest
from starpulse.contracts.api.dto.scheduler import QuietHours
from starpulse.contracts.api.dto.task_fields import Changes, DocLink, EditBase, Title
from starpulse.contracts.classification import Kind, Mode, Size
from starpulse.contracts.task_events import MemberKindSize
from starpulse.contracts.tiers import TIERS

#: The details a create takes besides its title, as one text value or a list of them. A create takes every one in its
#: single write: a second write to finish a task is refused as not on the board until the next scan places the card.
CREATE_TEXT = (
    "notes",
    "priority",
    "impact",
    "urgency",
    "tier",
    "milestone",
    "profile",
    "assignee",
    "status",
    "type",
    "source",
    "adrNeeded",
    "duplicateSearch",
    "duplicateResolution",
    "follows",
)
CREATE_LISTS = ("labels", "dependencies", "acceptanceCriteria", "references", "documentation", "definitionOfDone")
#: The lists whose every item must be nonblank, rather than dropped when blank.
_CREATE_NONBLANK = ("acceptanceCriteria", "definitionOfDone")
_PRIORITIES = frozenset({"high", "medium", "low"})  # also the levels of Impact and Urgency


def _nonblank(value: str) -> str:
    if not value.strip():
        raise ValueError("must not be blank")
    return value


#: Text a write names that must hold something: a blank name is an error, not an absent one.
NonBlank = Annotated[str, AfterValidator(_nonblank)]

class _Writer(_Request):
    """The writer a board write names: `actor` is `operator` from the page and `agent` from a session; a write naming
    neither is `anonymous`. The `session` and `harness` it names land on the change's `board:lanes` row."""

    actor: NonBlank | None = None
    session: NonBlank | None = None
    harness: NonBlank | None = None


class StartRequest(_Request):
    """`POST /api/start`: start a session for `task` on `profile`; `harness` defaults to `claude`.

    `assignee` is the legacy name of `profile` and is read when `profile` is absent.
    """

    task: str
    profile: str | None = None
    assignee: str | None = None
    harness: str | None = None
    mode: str | None = None
    actor: NonBlank | None = None
    session: NonBlank | None = None


class EditRequest(_Writer):
    """An edit: change fields of the task; `base` holds the value each changed field had when the page read it."""

    task: str
    base: EditBase
    changes: Changes
    comment: str | None = None
    break_glass: bool = Field(False, alias="breakGlass")  # an editor import: its Events are marked break-glass (D5)
    request_key: str | None = Field(
        None,
        min_length=1,
        max_length=128,
        description="The client's key for this send: an edit sent again with it answers the first send's answer.",
    )


class Park(_Request):
    """Pause the task on exactly one reason, which picks the lane: `untilTask` (tasks that must reach Done, or
    `TASK-N#K` for one open criterion of a task) and `until` (event subjects an alert or a deploy emits) wait;
    `operator` (what only the operator can do) needs attention."""

    untilTask: list[str] | None = None
    until: list[str] | None = None
    operator: str | None = None


class TaskPutRequest(_Writer):
    """`PUT /api/tasks/{id}`: write the task over the `base` it read, or reopen, complete, restore, retire, take it over, park
    it, ask the task actor to freeze or unfreeze it or dispatch a session to it.

    An edit names `changes` (and `base`, the value each changed field had when read) or a `comment`. `changes` that
    name only an `assignee` dispatch that session to the task, which the task actor pins; the `base` assignee is the
    holder, found dead, whose lease the dispatch ends first. Otherwise the
    body names exactly one of `reopen` (the Done task goes back to In Progress, with this reason), `completed: true`
    (the Done task moves into the board's completed tasks), `archived: false` (the archived task returns to the
    board), `retired: true` (the finished task goes off the board into the history store's retired tasks),
    `interactive: true` (the unattended task is taken over), `park` (the held task pauses for the one
    reason it names, with the `comment` beside it), `freeze` (the task actor freezes the task in its lane, for this
    reason) and `unfreeze: true` (the task actor lifts the freeze; only the operator or the freezer may ask it).
    """

    base: EditBase = Field(default_factory=EditBase)
    changes: Changes = Field(default_factory=Changes)
    comment: str | None = None
    break_glass: bool = Field(False, alias="breakGlass")
    request_key: str | None = Field(None, min_length=1, max_length=128)
    reopen: NonBlank | None = None
    completed: Literal[True] | None = None
    archived: Literal[False] | None = None
    retired: Literal[True] | None = None
    interactive: Literal[True] | None = None
    park: Park | None = None
    freeze: NonBlank | None = None
    unfreeze: Literal[True] | None = None

    @model_validator(mode="after")
    def _one_write(self) -> TaskPutRequest:
        verbs = ("reopen", "completed", "archived", "retired", "interactive", "park", "freeze", "unfreeze")
        named = [name for name in verbs if getattr(self, name) is not None]
        if len(named) > 1 or (named and (self.changes or (self.comment and named != ["park"]))):
            raise ValueError(
                "name changes, or exactly one of reopen, completed, archived, retired, interactive, park, freeze and unfreeze"
            )
        return self


class TaskDeleteRequest(_Writer):
    """`DELETE /api/tasks/{id}`: archive the task, recording `reason` when it is not blank; the body is optional."""

    reason: str | None = None




class CreateSpec(_Request):
    """One task a create files: its `title` and details, and an optional `ref` that a sibling in the same batch names
    as `ref:<label>` in its `dependencies`.

    Text is trimmed; list items are trimmed and blank ones dropped, or refused where the list must hold only text.
    `task` and `skill` are read and left unused by a create.
    """

    ref: str | None = None
    title: Title
    brief: Brief
    notes: str | None = None
    priority: str | None = None
    impact: str | None = None
    urgency: str | None = None
    tier: str | None = None
    milestone: str | None = None
    profile: str | None = None
    assignee: str | None = None
    status: str | None = None
    type: str | None = None
    source: str | None = None
    adrNeeded: str | None = None
    duplicateSearch: str | None = None
    duplicateResolution: str | None = None
    duplicateQueries: list[str] | None = Field(
        None,
        description="Words to search the board for a task that does this work: the server searches them, the citations "
        "in the text and its meaning, and records what it finds as `duplicateSearch`.",
    )
    checkDuplicates: bool = Field(False, description="Answer the duplicate search's record and file nothing.")
    follows: str | None = None
    task: str | None = None
    kind: Kind | None = Field(None, description="The kind of work the task is.")
    size: Size | None = Field(None, description="The task's size in points.")
    mode: Mode | None = Field(None, description="Whether a person attends the task's session.")
    skill: str | None = None
    labels: list[str] | None = None
    dependencies: list[str] | None = None
    blocks: list[str] | None = Field(None, description="Tasks that gain the new task as a dependency.")
    acceptanceCriteria: list[str] | None = None
    references: list[str] | None = None
    documentation: list[DocLink] | None = None
    definitionOfDone: list[str] | None = None
    members: dict[str, MemberKindSize] | None = None

    @field_validator(*CREATE_TEXT)
    @classmethod
    def _trimmed(cls, value: str | None) -> str | None:
        return None if value is None else value.strip()

    @field_validator("priority", "impact", "urgency")
    @classmethod
    def _known_priority(cls, value: str | None) -> str | None:
        if value and value.lower() not in _PRIORITIES:
            raise ValueError("must be high, medium or low")
        return value and value.lower()

    @field_validator("tier")
    @classmethod
    def _known_tier(cls, value: str | None) -> str | None:
        if value and value.lower() not in TIERS:
            raise ValueError(f"must be one of {', '.join(TIERS)}")
        return value and value.lower()

    @field_validator(*CREATE_LISTS, "duplicateQueries", "blocks")
    @classmethod
    def _kept(cls, value: list[str] | None, info: ValidationInfo) -> list[str] | None:
        if value is None:
            return None
        kept = [item.strip() for item in value if item.strip()]
        if info.field_name in _CREATE_NONBLANK and len(kept) != len(value):
            raise ValueError("must be a list of nonblank text")
        return kept


class CreateRequest(_Writer, CreateSpec):
    """`PUT /api/tasks`: create a task in the lane `status` names or else the board's starting lane, stamped
    `created_by: <harness>:<session>`, or each of `tasks` in one call, each with its own title and details.
    """

    title: Title | None = None
    brief: Brief | None = None  # type: ignore[assignment]
    tasks: list[CreateSpec] | None = Field(None, min_length=1)
    request_key: str | None = Field(
        None,
        min_length=1,
        max_length=128,
        description="The client's key for this send: a create sent again with it answers the first send's answer.",
    )

    @model_validator(mode="after")
    def _one_of_title_and_tasks(self) -> CreateRequest:
        if (self.title is None) == (self.tasks is None):
            raise ValueError("name exactly one of title and tasks")
        if self.tasks is None and self.brief is None:
            raise ValueError("a task takes a brief")
        return self


class MilestoneCreateRequest(_Request):
    """`PUT /api/milestones`: open a milestone; only the title is required."""

    title: str
    outcome: str | None = None
    specs: list[str] | None = None
    adrs: list[str] | None = None
    retro: str | None = None


class NoFilter(_Request):
    """The `filter` of a list that keeps every record: it takes no field."""


class MilestoneListRequest(_Request):
    """`POST /api/milestones`: the page of the open milestones from `offset`, at most `limit` of them."""

    offset: Annotated[int, Field(ge=0)] = 0
    limit: Annotated[int, Field(ge=1)] = 50
    filter: Annotated[NoFilter, Field(default_factory=NoFilter)]


class MachineFilter(_Request):
    """The `filter` of `POST /api/machines`: `name` keeps the one machine of that name."""

    name: str | SkipJsonSchema[None] = None


class MachineListRequest(_Request):
    """`POST /api/machines`: the page of the declared machines, by name, from `offset`, at most `limit` of them."""

    offset: Annotated[int, Field(ge=0)] = 0
    limit: Annotated[int, Field(ge=1)] = 50
    filter: Annotated[MachineFilter, Field(default_factory=MachineFilter)]


class DailyReportFilter(_Request):
    """The `filter` of `POST /api/daily-reports`: `machine`, `since` and `until` (inclusive local dates in
    America/Phoenix) are required, `state` keeps the transitions out of that state, and `bucket` sums the rows per `day`,
    `month`, `year` or the whole `range`."""

    machine: str | None = None
    since: date | None = None
    until: date | None = None
    state: str | None = None
    bucket: Literal["day", "month", "year", "range"] = "range"


class DailyReportListRequest(_Request):
    """`POST /api/daily-reports`: one machine's counts and summed durations over a range of days, read from the daily
    report rows, `limit` buckets from `offset`."""

    offset: Annotated[int, Field(ge=0)] = 0
    limit: Annotated[int, Field(ge=1, le=10_000)] = 1_000
    filter: DailyReportFilter


class JobListRequest(_Request):
    """`POST /api/jobs`: the page of the workflows the runs adapters report from `offset`, at most `limit` of them."""

    offset: Annotated[int, Field(ge=0)] = 0
    limit: Annotated[int, Field(ge=1)] = 50
    filter: Annotated[NoFilter, Field(default_factory=NoFilter)]


class MilestonePutRequest(_Request):
    """`PUT /api/milestones/{id}`: replace the `title`, `outcome`, `specs`, `adrs` or `retro` named, if the milestone
    still reads `base`, the `revision` of the record the caller read. `archived: false` first returns an archived
    milestone to the open milestones, unchanged."""

    base: NonBlank
    title: str | None = None
    outcome: str | None = None
    specs: list[str] | None = None
    adrs: list[str] | None = None
    retro: str | None = None
    archived: Literal[False] | None = None


class DocCreateRequest(_Request):
    """`PUT /api/docs`: file a doc; only the title is required. `type` is `specification`, `guide`, `readme`, `postmortem` or `other`; `extension` (default `md`) is the file's type."""

    title: str
    type: str | None = None
    folder: str | None = None
    body: str | None = None
    extension: str | None = None


class DocFilter(_Request):
    """The `filter` of `POST /api/docs`: `ids` names the docs to keep, in the order wanted."""

    ids: list[str]


class DocListRequest(_Request):
    """`POST /api/docs`: the page of the docs `filter.ids` names from `offset`, at most `limit` of them, bodies left
    out."""

    offset: Annotated[int, Field(ge=0)] = 0
    limit: Annotated[int, Field(ge=1)] = 50
    filter: DocFilter


class DocPutRequest(_Request):
    """`PUT /api/docs/{id}`: replace the `title`, `type` or `body` named, if the doc still reads `base`, the `revision`
    of the record the caller read. `archived: false` first returns an archived doc to `folder` under the board's docs
    (the docs folder itself when absent), unchanged; a `folder` on an open doc moves it there."""

    base: NonBlank
    title: str | None = None
    type: str | None = None
    body: str | None = None
    archived: Literal[False] | None = None
    folder: str | None = None


class SchedulerRequest(_Request):
    """The scheduler's part of `PUT /api/admin`: whether the scheduler admits tasks, which harness it starts on, its quiet
    hours, the selected harness's session cap and/or the cpu and memory limits."""

    enabled: bool | None = None
    harness: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)] | None = None
    quietHours: QuietHours | None = None
    sessionCap: StrictInt | None = Field(
        default=None,
        gt=0,
        description="The selected harness's session cap, a whole number above zero that overrides `starpulse.toml`; null clears it.",
    )
    cpuLimit: StrictInt | StrictFloat | None = Field(
        default=None,
        gt=0,
        le=100,
        description="The cpu limit in percent, above 0 and at most 100, that overrides `starpulse.toml`; null clears it.",
    )
    memoryLimit: StrictInt | StrictFloat | None = Field(
        default=None,
        gt=0,
        le=100,
        description="The memory limit in percent, above 0 and at most 100, that overrides `starpulse.toml`; null clears it.",
    )


class DisplayPatch(_Request):
    """The display choices a write changes; a field left out keeps its value."""

    scale: Scale | None = None
    motion: bool | None = None
    view: OpensOn | None = None
    density: Density | None = None
    clock: Clock | None = None


class KeepPatch(_Request):
    """The keep choices of one view a write changes; a field left out keeps its value."""

    keep: KeepMode | None = None
    hours: KeepHours | None = None


class BoardPatch(_Request):
    """The Board choices a write changes; a view left out keeps its keep."""

    starmap: KeepPatch | None = None
    kanban: KeepPatch | None = None


class AdminRequest(SchedulerRequest):
    """`PUT /api/admin`: any of the scheduler's settings, a patch of the display and Board choices and/or a whole theme;
    a field left out keeps its value."""

    display: DisplayPatch | None = None
    board: BoardPatch | None = None
    theme: Theme | None = None


class HarnessesRequest(_Request):
    """`PUT /api/harnesses`: the tier names in order and/or each harness that changes, whole, by name; a harness left
    out keeps its config, and the result must still define every tier on every harness."""

    tiers: list[NonBlank] | None = None
    harnesses: list[HarnessBodyRequest] | None = None


class StepsRequest(_Request):
    """`POST /api/steps`: the seconds each step of one `command` run took, and its reuse hit or miss.

    `steps` names at most 100 steps (`[a-z0-9_.:-]`, 64 characters) with their seconds; `outcome` is how the run ended.
    """

    command: Annotated[str, StringConstraints(pattern=r"^[a-z0-9_.:-]{1,64}$")]
    outcome: Literal["ok", "failed"]
    steps: dict[Annotated[str, StringConstraints(pattern=r"^[a-z0-9_.:-]{1,64}$")], Annotated[float, Field(ge=0)]] = (
        Field(default_factory=dict, max_length=100)
    )
    reuse: Literal["hit", "miss"] | None = None


#: `<kind>:<adapter instance>:<id>`: the core reads the kind and the instance, and only the owning adapter parses the id.
RefText = Annotated[str, StringConstraints(pattern=r"^(change|commit|session|repository|check):[a-z][a-z0-9-]*:.+$")]
#: The roles a session asks for; `holds` is written only by the task actor when it makes a session holder.
LinkRole = Literal["delivers", "cites"]


class LinkPutRequest(_Request):
    """`PUT /api/tasks/{id}/links`: the session `session` of `harness` asks the task actor to link the task to the
    pull request `ref` names, or `url` turns into through the configured forge. Give exactly one of `ref` and `url`."""

    role: LinkRole
    ref: RefText | None = None
    url: str | None = None
    session: NonBlank
    harness: NonBlank

    @model_validator(mode="after")
    def _one_target(self) -> LinkPutRequest:
        if (self.ref is None) == (self.url is None):
            raise ValueError("give exactly one of ref and url")
        return self


class LinkDeleteRequest(_Request):
    """`DELETE /api/tasks/{id}/links`: the session `session` of `harness` asks the task actor to remove the `role` link
    to `ref`."""

    role: LinkRole
    ref: RefText
    session: NonBlank
    harness: NonBlank
