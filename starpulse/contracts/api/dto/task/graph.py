"""The models more than one API response draws, so a field is declared once, here, in the order they depend on each
other."""

from typing import Annotated, Literal

from pydantic import AwareDatetime, ConfigDict, Field, WithJsonSchema

from starpulse.contracts.api._base import _Api
from starpulse.contracts.api.dto.machine import HeldNext
from starpulse.contracts.api.dto.scheduler import (
    QuietHours,
    SchedulerBlock,
    SchedulerCapacityLimits,
    SchedulerDimension,
    SchedulerGateRow,
    SchedulerHarnessSessions,
    SchedulerLaunch,
    SchedulerNext,
    SchedulerOperatorTask,
    SchedulerPause,
    SchedulerSession,
    SchedulerSessionCap,
)
from starpulse.contracts.policies.guards import RuleBreak
from starpulse.contracts.sessions.harness import Harness
from starpulse.contracts.values.pull_values import ChecksVerdict, Conflict
from starpulse.contracts.values.store_values import PullState


class PullRequestCard(_Api):
    """A pull request's card fields: the verdicts its forge adapter last reported (Summary and stream)."""

    model_config = ConfigDict(json_schema_extra=lambda schema, _: schema.pop("title"))

    id: str | None = Field(
        None,
        description="The UUID of the pull request's row; null for a card drawn before the server kept it, until the "
        "server redraws it at its next start. Output only.",
        json_schema_extra={"readOnly": True, "format": "uuid"},
    )
    repo: str = Field(..., description="The repository on its forge, `owner/name`.")
    number: int = Field(..., description="Its number in that repository.")
    state: PullState = Field(..., description="Whether it is open, merged, or closed without merging.")
    isDraft: bool = Field(..., description="Whether it is still a draft.")
    checksVerdict: Literal[ChecksVerdict.PASSED, ChecksVerdict.FAILED, ChecksVerdict.PENDING] = Field(
        ..., description="Whether the checks the forge requires on the head passed, failed, or are still pending."
    )
    checksSettled: bool = Field(
        ..., description="False while a failed verdict still has a required check running; true otherwise."
    )
    conflictVerdict: Literal[Conflict.MERGEABLE, Conflict.CONFLICTED, Conflict.UNKNOWN] = Field(
        ...,
        description="Whether the head merges cleanly into its base; unknown until the forge has answered for the current head and base.",
    )
    threads: int = Field(..., ge=0, description="The number of unresolved review conversations.")
    url: str = Field(..., description="The pull request's page on its forge.", json_schema_extra={"format": "uri"})
    delivered: Annotated[bool | None, WithJsonSchema({"type": ["boolean", "null"]})] = Field(
        None,
        description="Whether the listed task delivers it, rather than only citing it; null where the read names no task.",
    )
    mergeSha: Annotated[str | None, WithJsonSchema({"type": ["string", "null"]})] = Field(
        None, description="The merge commit, null until merged."
    )
    mergedOn: AwareDatetime | None = Field(None, description="When it merged, null until merged.")


class GraphSessionActivity(_Api):
    """What a task's holder session is doing now."""

    state: str
    last_turn_at: str | None = None


class ActorVerdict(_Api):
    """What a guard says to one actor about a move."""

    actor: str = Field(..., description="The actor the verdict is for, such as `agent` or `operator`.")
    allowed: bool = Field(..., description="Whether the guard lets this actor make the move.")
    reason: str = Field(..., description="What the refusing guard needs; empty when allowed.")
    skill: str = Field(..., description="The skill that produces what the guard needs; empty when allowed.")
    warnings: list[RuleBreak] = Field(
        ..., description="The lane rules the move breaks that this actor may break; empty when it breaks none."
    )


class GraphMove(_Api):
    """The verdict on moving a task to one column: allowed, or guarded by a declared rule."""

    to: str = Field(..., description="The column's state id.")
    allowed: bool = Field(
        ...,
        description="Whether no guard would refuse the move. Rules that ask about a pull request, another task, a link or "
        "the model and effort matrix are not checked, so true does not promise the write passes.",
    )
    reason: str = Field(..., description="What the refusing guard needs; empty when allowed.")
    skill: str = Field(..., description="The skill that produces what the guard needs; empty when allowed.")
    writers: list[str] = Field(
        ...,
        description="The actors the machine declares for the event behind the move; empty when any actor may make it.",
    )
    actors: list[ActorVerdict] = Field(
        ...,
        description="The verdict for an actor a guard treats apart from the rest; any other actor meets the move's own.",
    )
    warnings: list[RuleBreak] = Field(
        ..., description="The lane rules the move breaks that only warn whoever makes it; empty when it breaks none."
    )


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

    id: str = Field(..., description="The item's UUID.")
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
        description="The `source` of the dependency's link row: the incident's, such as `incident:ci.wedged`, when `kind` "
        "is `INCIDENT`, else null.",
    )


class Incident(_Api):
    """The incident a task owns, as the board stores it."""

    source: str = Field(..., description="The incident's source, such as `incident:ci.wedged`.")
    openedAt: AwareDatetime | None = Field(
        None, description="When it opened; null on a record kept before the time was."
    )
    finders: list[str] = Field(..., description="The sessions that opened or joined it.")
    topic: str = Field(..., description="The topic it was posted to: the second token of its source.")
    failingPull: bool = Field(..., description="It holds only tasks whose pull request checks fail.")
    fixPulls: list[str] = Field(..., description="The pages of the pull requests the owner delivers its fix through.")
    parked: list[Ref] = Field(..., description="Every task it parked, oldest first, released ones included.")


class MachineRow(_Api):
    """One task of a machine other than the board, as the stored body draws it under `machine`, less its trail."""

    machine: str
    id: str
    title: str
    model: str
    task: str | None = Field(None, description="The board task it is tied to, null when none.")
    state: str
    steps: int
    active: AwareDatetime


class GraphSchedulerHarnessSessions(SchedulerHarnessSessions):
    """One harness's sessions in flight against its own session cap."""

    harness: Harness = Field(..., description="The harness the sessions run on.")


class SchedulerChange(_Api):
    """The scheduler's status after one change, as `GET /api/v1/admin` serves it: whether it admits tasks and the capacity strip's readings.
    A field a server without a dispatch loop does not serve is null."""

    enabled: bool = Field(..., description="Whether autopilot is on, so the scheduler admits tasks.")
    harness: Harness = Field(..., description="The harness it starts sessions on.")
    quietHours: QuietHours | None = Field(
        None, description="The daily window it admits nothing in; null when none is set."
    )
    sessionCap: SchedulerSessionCap | None = Field(
        None, description="The session cap that harness runs under; null when the server does not serve it."
    )
    capacityLimits: SchedulerCapacityLimits | None = Field(
        None, description="The cpu and memory limits it admits against; null when the server does not serve them."
    )
    fullAccounts: bool = Field(
        False,
        description="Whether a session may start on an account at its usage cap when none is under it; false refuses it.",
    )
    sampledAt: AwareDatetime | None = Field(None, description="When the loop last sampled, null before the first.")
    dimensions: list[SchedulerDimension] = Field(
        ..., description="Each capacity's use against its limit; empty before the first sample."
    )
    inFlight: list[SchedulerSession] | None = Field(
        None,
        description="The sessions it started whose task is still running; null when the server runs no dispatch loop.",
    )
    next: SchedulerNext | None = Field(
        None, description="The task it would start next, or what the first in line waits on; null when none is in line."
    )
    launching: list[SchedulerLaunch] | None = Field(
        None,
        description="The tasks it picked that are still ready while their sessions launch, oldest pick first; null when "
        "the server runs no dispatch loop.",
    )
    pauses: list[SchedulerPause] | None = Field(
        None, description="Each harness it starts nothing on for now; null when none is paused."
    )
    sessionsByHarness: list[GraphSchedulerHarnessSessions] | None = Field(
        None, description="Each harness's sessions against its cap; null when the server runs no dispatch loop."
    )
    blockedBy: list[SchedulerBlock] | None = Field(
        None, description="What holds admission back now; null or empty when nothing does."
    )
    gateHistory: list[SchedulerGateRow] | None = Field(
        None, description="The kept readings, oldest first; null when the server runs no dispatch loop."
    )
    needsOperator: list[SchedulerOperatorTask] | None = Field(
        None,
        description="The tasks ready to start that need a decision from the operator; null when the server runs no "
        "dispatch loop.",
    )


class HealthComponent(_Api):
    name: str
    ready: bool
    detail: str


class Health(_Api):
    """What a page reads of the server: whether it can serve the board, which build it runs, whether it announced a restart."""

    components: list[HealthComponent] = Field(
        ..., description="Each readiness component, as `GET /api/v1/health` reports it."
    )
    build: str | None = Field(None, description="The build id the server runs, or null when it names none.")
    restarting: bool = Field(
        ..., description="True once the server announced it is restarting: the stream ends soon after."
    )
    at: AwareDatetime = Field(..., description="The server's clock when this event was made.")
