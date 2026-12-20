"""The models more than one API response draws, so a field is declared once, here, in the order they depend on each
other."""

from typing import Annotated, Literal, NewType

from pydantic import AwareDatetime, ConfigDict, Field, WithJsonSchema

from starpulse.contracts.adapters import RuleBreak
from starpulse.contracts.api._base import _Api
from starpulse.contracts.api.dto.machine import HeldNext, Machine
from starpulse.contracts.api.dto.scheduler import (
    QuietHours,
    SchedulerBlock,
    SchedulerCapacityLimits,
    SchedulerDimension,
    SchedulerGateRow,
    SchedulerHarnessSessions,
    SchedulerNext,
    SchedulerOperatorTask,
    SchedulerPause,
    SchedulerSession,
    SchedulerSessionCap,
)
from starpulse.contracts.harness import Harness
from starpulse.contracts.task_rows import PullState

#: An item's id: its UUID, or its key while it has none.
ID = NewType("ID", str)


class PullRequestCard(_Api):
    """A pull request's card fields: the verdicts its forge adapter last reported (Summary and stream)."""

    model_config = ConfigDict(json_schema_extra=lambda schema, _: schema.pop("title"))

    repo: str = Field(..., description="The repository on its forge, `owner/name`.")
    number: int
    state: PullState
    isDraft: bool
    checksVerdict: Literal["passed", "failed", "pending"] = Field(
        ..., description="Whether the checks the forge requires on the head passed, failed, or are still pending."
    )
    checksSettled: bool = Field(
        ..., description="False while a failed verdict still has a required check running; true otherwise."
    )
    conflictVerdict: Literal["mergeable", "conflicted", "unknown"] = Field(
        ...,
        description="Whether the head merges cleanly into its base; unknown until the forge has answered for the current head and base.",
    )
    threads: int = Field(..., ge=0, description="The number of unresolved review conversations.")
    url: str = Field(..., description="The pull request's page on its forge.", json_schema_extra={"format": "uri"})
    delivered: Annotated[bool | None, WithJsonSchema({"type": ["boolean", "null"]})] = Field(
        None,
        description="Whether the listed task delivers it, rather than only citing it; null where the read names no task.",
    )


class GraphSessionActivity(_Api):
    """What a task's holder session is doing now."""

    state: str
    last_turn_at: str | None = None


class LaneStep(_Api):
    """One lane change of a task."""

    at: AwareDatetime = Field(..., description="When it happened.")
    from_: str | None = Field(None, alias="from", description="The lane it left, null for the task's first.")
    to: str
    by: str | None = Field(
        None, description="The actor that made the change, null on a change recorded before actors were kept."
    )


class Creation(_Api):
    """Who created a task, and when."""

    at: AwareDatetime = Field(..., description="When it happened.")
    by: str = Field(..., description="The session `created_by` names, else the actor that made the task.")


class ActorVerdict(_Api):
    """What a guard says to one actor about a move."""

    actor: str
    allowed: bool
    reason: str
    skill: str
    warnings: list[RuleBreak]


class GraphMove(_Api):
    """The verdict on moving a task to one column: allowed, or guarded by a declared rule."""

    to: str = Field(..., description="The column's state id.")
    allowed: bool
    reason: str
    skill: str
    writers: list[str] = Field(
        ...,
        description="The actors the machine declares for the event behind the move; empty when any actor may make it.",
    )
    actors: list[ActorVerdict] = Field(
        ...,
        description="The verdict for an actor a guard treats apart from the rest; any other actor meets the move's own.",
    )
    warnings: list[RuleBreak]


class Worked(_Api):
    """A task's closed stays in the working lane; the stay it is in now, if any, is not among them."""

    seconds: float = Field(..., description="Their total length in seconds.")
    stays: int = Field(..., description="How many there are.")


class StateTime(_Api):
    """A task's closed stays in one lane; the stay it is in now, if any, is not among them."""

    seconds: float = Field(..., description="Their total length in seconds.")
    stays: int = Field(..., description="How many there are.")


class TaskSkill(_Api):
    """The skill a held task is in: its machine's states in order, the state it holds and the edge its machine hands to next."""

    name: str = Field(..., description="The skill machine's name.")
    states: list[str] = Field(..., description="The machine's state ids, in the order it declares them.")
    current: str | None = Field(None, description="The state the task holds, null when it holds none.")
    next: HeldNext | None = Field(
        None, description="The edge a finished skill hands to; null when the machine declares none."
    )


class Ref(_Api):
    """A reference to another board item: stored by `id`, its `key` filled in on read."""

    id: ID = Field(..., description="The item's UUID, its key for an item never stamped with one.")
    key: str


class Dependency(_Api):
    """One thing a task waits on."""

    kind: Literal["TASK", "INCIDENT", "OPERATOR"] = Field(
        ..., description="The `kind` of the dependency's link row: `INCIDENT` for an incident's park, else `TASK`."
    )
    task: Ref | None = Field(
        None, description="The task waited on, when `kind` is `TASK` or `INCIDENT`: an incident's owner."
    )
    criterion: int | None = Field(
        None,
        description="The one acceptance criterion of `task` waited on, such as 2 for `TASK-5#2`; null for the whole task.",
    )
    question: str | None = Field(None, description="The question asked, when `kind` is `OPERATOR`.")
    source: str | None = Field(
        None,
        description="The `source` of the dependency's link row: the incident's, such as `incident.ci.wedged`, when `kind` "
        "is `INCIDENT`, else null.",
    )


class Incident(_Api):
    """The incident a task owns, as the board stores it."""

    source: str = Field(..., description="The incident's source, such as `incident.ci.wedged`.")
    openedAt: AwareDatetime | None = Field(
        None, description="When it opened; null on a record kept before the time was."
    )
    finders: list[str] = Field(..., description="The sessions that opened or joined it.")
    topic: str = Field(..., description="The topic it was posted to: the second token of its source.")
    failingPull: bool = Field(..., description="It holds only tasks whose pull request checks fail.")
    fixPulls: list[str] = Field(..., description="The pages of the pull requests the owner delivers its fix through.")
    parked: list[Ref] = Field(..., description="Every task it parked, oldest first, released ones included.")


class TrailStep(_Api):
    """One step of a machine task's trail: the state it entered, the event that moved it and when."""

    state: str
    event: str
    at: AwareDatetime
    id: str | None = None


class MachineRow(_Api):
    """One task of a machine other than the board, as the stored body draws it under `machine`, less its trail."""

    machine: str
    id: ID
    title: str
    model: str
    task: str | None = Field(None, description="The board task it is tied to, null when none.")
    state: str
    steps: int
    active: AwareDatetime


class MachineTask(MachineRow):
    """One task of a machine other than the board, as the stored body draws it under `machine`."""

    trail: list[TrailStep]


class SettledTask(_Api):
    """One finished task of the last day, as the stored board body's `settled` map holds it. `state` is `completed` or the other settled state, `at` when it settled and `created` when it was made (null when the read model does not hold it)."""

    id: ID
    state: str
    at: AwareDatetime | None = None
    created: AwareDatetime | None = None
    title: str
    model: str
    effort: str = ""
    milestone: str
    labels: list[str]


class MilestoneCount(_Api):
    """One milestone's count of tasks completed in the last day."""

    milestone: str
    done: int


class GraphSchedulerHarnessSessions(SchedulerHarnessSessions):
    """One harness's sessions in flight against its own session cap."""

    harness: Harness


class SchedulerChange(_Api):
    """The scheduler's status after one change, as `GET /api/admin` serves it: whether it admits tasks and the capacity strip's readings.
    A field a server without a dispatch loop does not serve is null."""

    enabled: bool
    harness: Harness
    quietHours: QuietHours | None = None
    sessionCap: SchedulerSessionCap | None = None
    capacityLimits: SchedulerCapacityLimits | None = None
    fullAccounts: bool = False
    sampledAt: AwareDatetime | None = Field(None, description="When the loop last sampled, null before the first.")
    dimensions: list[SchedulerDimension]
    inFlight: list[SchedulerSession] | None = None
    next: SchedulerNext | None = None
    pauses: list[SchedulerPause] | None = None
    sessionsByHarness: list[GraphSchedulerHarnessSessions] | None = None
    blockedBy: list[SchedulerBlock] | None = None
    gateHistory: list[SchedulerGateRow] | None = None
    needsOperator: list[SchedulerOperatorTask] | None = None


class SchedulerRead(_Api):
    """The scheduler's status and the stream position it was read at."""

    position: int
    status: SchedulerChange


class GraphMachine(Machine):
    """A machine the page draws: its states, transitions and the machines that open under it. `name` is the machine's key; the rest match the REST `Machine`."""

    name: str


class BoardPoint(_Api):
    x: float
    y: float


class BoardSunLine(_Api):
    text: str
    size: float = Field(..., description="The line's text size, in sky units.")
    y: float = Field(..., description="The line's centre, as an offset from the sun's centre.")
    sub: bool = Field(..., description="True for the task count's line, false for a name's.")


class BoardPlace(_Api):
    id: str = Field(..., description="The Board state's id.")
    x: float
    y: float
    r: float = Field(..., description="The sun's radius, in sky units.")
    R: float = Field(..., description="The state's footprint radius, in sky units.")
    lines: list[BoardSunLine] = Field(..., description="The state's name broken into lines, then its count's.")


class BoardRoute(_Api):
    source: str
    target: str
    bends: list[BoardPoint] = Field(..., description="The Board path's bends from its source's edge to its target's.")


class BoardLevel(_Api):
    """The Board laid out in `lines` lines of states."""

    lines: int
    shape: float = Field(..., description="The canvas shape this layout was made for: its width over its height.")
    width: float = Field(..., description="The sky's width, in sky units.")
    height: float = Field(..., description="The sky's height, in sky units.")
    zoom: float = Field(..., description="The zoom this line count holds down to.")
    states: list[BoardPlace]
    paths: list[BoardRoute]


class HealthComponent(_Api):
    name: str
    ready: bool
    detail: str


class Health(_Api):
    """What a page reads of the server: whether it can serve the board, which build it runs, whether it announced a restart."""

    components: list[HealthComponent] = Field(
        ..., description="Each readiness component, as `GET /api/health` reports it."
    )
    build: str | None = Field(None, description="The build id the server runs, or null when it names none.")
    restarting: bool = Field(
        ..., description="True once the server announced it is restarting: the stream ends soon after."
    )
    at: AwareDatetime = Field(..., description="The server's clock when this event was made.")
