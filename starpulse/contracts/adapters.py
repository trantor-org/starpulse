"""The contracts an adapter writes (board, machine events, runs and their pools) and the task key it declares.

An adapter is a producer of these records for StarPulse: a Backlog.md reader writes
`BoardTask`s, a harness or git hook writes `MachineEvent`s, and a scheduler reader writes `Dag`s, each with its
`ActiveRun`s, and the `Pool`s they run on.
Each model is also published as a JSON Schema at its `SCHEMA_PATHS` entry, regenerated with
`python -m starpulse.contracts`; `starpulse.runtime.adapter_kit` runs an adapter's output against them.
"""

import uuid
from collections.abc import Mapping
from pathlib import Path
from typing import Annotated, Any, Literal, Protocol, Self, get_args

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, RootModel, model_validator

from starpulse.contracts.harness import Harness, SessionId
from starpulse.contracts.store_values import RunStatus
from starpulse.contracts.task_keys import TaskKeys
from starpulse.contracts.tiers import DEFAULT_TIER, TIERS, Tier

__all__ = [
    "ADAPTER_MODELS",
    "CONTRACTS",
    "DEFAULT_TIER",
    "TIERS",
    "EVENT_STREAMS",
    "LAST_OUTCOMES",
    "SCHEMAS",
    "ActiveRun",
    "BoardTask",
    "BridgeMessage",
    "ChangeRef",
    "CloudEvent",
    "CommitRef",
    "Dag",
    "LaneEvent",
    "LinkRequest",
    "MachineEvent",
    "Move",
    "PipelineEvent",
    "Pool",
    "PrunedTasks",
    "RecentRun",
    "Rerun",
    "RunEvent",
    "RunEventsSink",
    "RunStatus",
    "SessionRef",
    "TestRef",
    "PipelineRef",
    "REF_PATTERN",
    "RefKind",
    "MAX_CITES",
    "StartFailedError",
    "StartIntent",
    "Step",
    "TaskKeys",
]


#: Each adapter to the models it reports, which a policy condition can name beside StarPulse's own.
ADAPTER_MODELS: dict[str, tuple[str, ...]] = {"github": ("pull_request",)}


class StartFailedError(Exception):
    """A runs adapter's start capability could not start the workflow; its message is the reason shown to the operator.

    `unanswered` marks a start whose service gave no answer, so its session may still be launching. `board_fault` marks one
    the board's own request or the service failed (a bad request it built, or a server error), not the task: a deploy can
    fix it.
    """

    def __init__(self, message: str, *, unanswered: bool = False, board_fault: bool = False) -> None:
        super().__init__(message)
        self.unanswered = unanswered
        self.board_fault = board_fault


class _Contract(BaseModel):
    """A record StarPulse reads: unknown fields are an error, so a misspelt one is not silently lost."""

    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)


class RuleBreak(_Contract):
    """One board rule a move breaks: what it needs and the skill that produces it."""

    reason: str = Field(description="What the broken rule needs.")
    skill: str = Field(default="", description="The skill that produces what the rule needs; empty when none.")


def _known(model: type[BaseModel], raw: dict[str, Any]) -> dict[str, Any]:
    kept = {key: value for key, value in raw.items() if key in model.model_fields}
    return (
        {**kept, "warnings": [_known(RuleBreak, warning) for warning in kept["warnings"]]}
        if "warnings" in kept
        else kept
    )


class Verdict(_Contract):
    """What a guard says to one actor about a move: allowed, or the reason and skill of the rule that refuses it."""

    allowed: bool = Field(
        description="False when a guard would refuse the move to this actor. Rules that ask about a pull request, another task, a link or the model and effort matrix are not checked, so true does not promise the write passes."
    )
    reason: str = Field(default="", description="What the refusing guard needs; empty when allowed.")
    skill: str = Field(default="", description="The skill that produces what the guard needs; empty when allowed.")
    warnings: tuple[RuleBreak, ...] = Field(
        default=(),
        description="The lane rules the move breaks that this actor is warned of and may still make, each with its skill.",
    )


class Move(_Contract):
    """The verdict on moving a task to one column: allowed, or guarded by a declared rule."""

    allowed: bool = Field(
        description="False when a guard the board writer enforces would refuse the move. Rules that ask about a pull request, another task, a link or the model and effort matrix are not checked, so true does not promise the write passes."
    )
    reason: str = Field(
        default="",
        description="What the refusing guard needs; empty when the move is allowed, but for the archived move, which says how an agent requests it.",
    )
    skill: str = Field(default="", description="The skill that produces what the guard needs; empty when allowed.")
    writers: tuple[str, ...] = Field(
        default=(),
        description="The actors the machine YAML declares for the event behind the move; empty when it declares none, "
        "and then any actor may make it.",
    )
    actors: dict[str, Verdict] = Field(
        default_factory=dict,
        description="The verdict for an actor a guard treats apart from the rest, such as one it exempts or warns, by "
        "actor; any other actor meets the move's own.",
    )
    warnings: tuple[RuleBreak, ...] = Field(
        default=(), description="The lane rules the move breaks that the actor is warned of and may still make."
    )

    @classmethod
    def read(cls, raw: dict[str, Any]) -> Move:
        """A verdict from a server snapshot, dropping a field this client predates so a newer server never breaks it."""
        known = _known(cls, raw)
        actors = {actor: _known(Verdict, verdict) for actor, verdict in known.get("actors", {}).items()}
        return cls.model_validate({**known, "actors": actors})

    def permits(self, actor: str) -> bool:
        """False when the machine declares writers for the event and `actor` is none of them."""
        return not self.writers or actor in self.writers

    def for_actor(self, actor: str) -> Move:
        """The verdict as `actor` meets it: this move with the guard verdict kept for `actor`, or a refusal when `actor`
        is not among its writers."""
        move = self
        if (own := self.actors.get(actor)) is not None:
            move = self.model_copy(update=dict(own))
        if move.permits(actor):
            return move
        reason = move.reason or f"made by {', '.join(move.writers)}, not {actor}"
        return move.model_copy(update={"allowed": False, "reason": reason})


class BoardTask(_Contract):
    """One task on the board, as the latest observation of it."""

    id: str = Field(description="The task key, matching the adapter's declared `TaskKeys.key` (`PROJ-45`, `ENG-123`).")
    title: str = Field(description="The task's one-line title.")
    team: str = Field(
        pattern=r"\S",
        description="The team key the adapter derived from the tracker's own structure: a Backlog.md project, a "
        "GitHub repository. Never blank, so a task that belongs to no project is refused rather "
        "than counted under a default team.",
    )
    lane: str = Field(
        description="The id of the Board machine state the task is in (`in_progress`): its status, lower-cased, spaces as `_`."
    )
    dependencies: tuple[str, ...] = Field(default=(), description="Keys of the tasks this one waits on.")
    references: tuple[str, ...] = Field(
        default=(), description="Links and paths the task cites; the pull request URLs among them are drawn as its PRs."
    )
    settled: Literal["completed", "archived"] | None = Field(
        default=None,
        description="Set when the task has left the lanes for good, `completed` or `archived`; `lane` is then ignored.",
    )
    created_at: float | None = Field(
        default=None, description="When the task was created, in epoch seconds; None when the board does not say."
    )
    settled_at: float | None = Field(
        default=None,
        description="When a settled task settled, in epoch seconds; None when the board does not say or it is not settled.",
    )
    observed_at: float | None = Field(
        default=None,
        description="When the board saw the task in this state, in epoch seconds; None when it does not say. A move "
        "read live is dated by it, not by when StarPulse read it.",
    )
    model: str = Field(default="", description="The class of model the task's sessions run on; empty when unrouted.")
    effort: str = Field(default="", description="The effort the task's sessions run at; empty when it names none.")
    assignee: str = Field(
        default="",
        description="The session that last claimed the task, as its harness names it; empty when none has. `model` and `effort` say which agent the task is for.",
    )
    aliases: tuple[str, ...] = Field(
        default=(),
        description="Keys the task was known by before: a key it was renamed from. A read by one of them finds this task.",
    )
    labels: tuple[str, ...] = Field(default=(), description="The task's labels.")
    milestone: str = Field(default="", description="The milestone the task belongs to; empty when it has none.")
    impact: str = Field(
        default="",
        description="How much the work matters (`low`, `medium` or `high`); empty when the board keeps none. With `urgency` it picks the task's Priority weight.",
    )
    urgency: str = Field(
        default="",
        description="How soon the work matters (`low`, `medium` or `high`); empty when the board keeps none.",
    )
    tier: Tier = Field(
        default=DEFAULT_TIER,
        description="The `regression` override the task stores, else `standard`: the board derives `bug` and `decide` from the task's type and kind.",
    )
    adr_needed: str = Field(default="", description="Why the task needs an ADR; empty when it needs none.")
    duplicate_search: str = Field(
        default="", description="The queries the task's duplicate search ran; empty when none."
    )
    duplicate_resolution: str = Field(
        default="", description="How the task's duplicate search resolved its candidates; empty when none."
    )
    follows: str = Field(
        default="", description="The id of the finished task this one follows up; empty when it follows none."
    )
    type: str = Field(
        default="",
        description="The task's type, a name the deployment chooses (`spike`, `bug`); empty when it has none. StarPulse names no type.",
    )
    description: str = Field(default="", description="The task's description text, shown when the task is opened.")
    acceptance_criteria: tuple[str, ...] = Field(
        default=(),
        description="The text of each acceptance criterion, searched with the title and description; empty when the board keeps none.",
    )
    acceptance_checked: tuple[bool, ...] = Field(
        default=(),
        description="Whether each criterion in `acceptance_criteria` is checked, in the same order; a criterion past "
        "the end of this list is unchecked, so an adapter that keeps no checked state leaves it empty.",
    )
    pause_reason: str = Field(
        default="",
        description="Why a paused task waits for a person, the first line of the reason its board records; empty when "
        "the task is not paused or the board keeps none.",
    )
    notes: str = Field(
        default="",
        description="The task's running notes, searched with the title and description; empty when the board keeps none.",
    )
    comments: str = Field(
        default="",
        description="The text of the task's comments, searched with its notes; empty when the board keeps none.",
    )
    readable: str = Field(
        default="",
        description="The first rule the task's description breaks among the board's `readable` guards, with its line; "
        "empty when it reads well or the board keeps no such guard.",
    )
    moves: dict[str, Move] = Field(
        default_factory=dict,
        description="The verdict on each Board column the task may move to, by state id; empty for a settled task.",
    )


class MachineEvent(_Contract):
    """One event a lifecycle machine saw, keyed by the task or run it moved; the `machine:events` entry's fields."""

    event_id: str = Field(
        default="", description="The stream's unique id for the entry; absent from a record not read off a stream."
    )
    machine: str = Field(description="The machine's registry name (`in-progress`).")
    event: str = Field(description="The machine's own name for the event (`WORKTREE_READY`).")
    task: str | None = Field(default=None, description="The task key it moved; exactly one of `task` and `run` is set.")
    run: str | None = Field(default=None, description="The run id it moved; exactly one of `task` and `run` is set.")
    actor: str = Field(default="", description="Who or what fired the event: an agent, a hook, a DAG.")
    time: float = Field(
        description="When it happened, in epoch seconds; a stream carries it as text and it is read as a number."
    )
    source: str = Field(
        default="", description="The producer that posted it through the CloudEvents ingest; empty from a local writer."
    )
    data: dict[str, Any] | None = Field(
        default=None, description="The JSON object the producer attached through the CloudEvents ingest, if any."
    )

    @model_validator(mode="after")
    def _keyed_by_one(self) -> Self:
        if (self.task is None) == (self.run is None):
            raise ValueError("key a machine event by exactly one of task or run")
        return self


class CloudEvent(BaseModel):
    """One CloudEvents 1.0 structured event, as a producer builds it and the ingest reads it.

    `subject` is the task a machine event moves, or the run id of a Step event; `machine`, `actor` and `run` are the
    ingest's extensions. An attribute the spec lets a producer add beyond these is ignored.
    """

    model_config = ConfigDict(extra="ignore")

    specversion: Literal["1.0"] = "1.0"
    id: str = Field(
        default_factory=lambda: str(uuid.uuid4()), min_length=1, description="The event id; a post sent again keeps it."
    )
    source: str = Field(min_length=1, description="The producer's own name.")
    type: str = Field(min_length=1, description="The machine's event, or StepStarted or StepFinished for a run.")
    subject: str | None = Field(default=None, min_length=1)
    time: AwareDatetime | None = Field(
        default=None, description="RFC 3339 with an offset; the ingest's clock when absent."
    )
    machine: str | None = Field(default=None, min_length=1)
    actor: str | None = Field(default=None, min_length=1)
    run: str | None = Field(default=None, min_length=1)
    data: dict[str, Any] | None = None

    def wire(self) -> dict[str, Any]:
        """The JSON object a producer posts: only the attributes the event sets."""
        return self.model_dump(mode="json", exclude_none=True)


#: How many outcomes a step's `last` holds at most.
LAST_OUTCOMES = 5


class Step(_Contract):
    """One step of a DAG in its latest run."""

    name: str = Field(description="The step's name, unique within its DAG.")
    depends: tuple[str, ...] = Field(description="Names of the steps that must finish before this one starts.")
    status: RunStatus = Field(description="The step's status in the latest run.")
    raw: str | None = Field(
        default=None, description="The engine's own status for the step when it differs from `status`, shown as is."
    )
    kind: str | None = Field(description="The phase kind the step declares (`agent`), or None when it declares none.")
    precondition: str | None = Field(
        description="What must hold for the step to run, as the scheduler states it; None when it declares none."
    )
    lock: str | None = Field(
        description="The lock the step takes so no other holder runs at once; None when it declares none or the "
        "scheduler has no lock to declare."
    )
    last: tuple[RunStatus, ...] = Field(
        max_length=LAST_OUTCOMES,
        description="The step's outcomes in the runs that are over, newest first, at most five; empty when the "
        "scheduler keeps none or the step never ran.",
    )


class Rerun(_Contract):
    """What a DAG declares about a rerun of it: safe (all None), once per `key`, or repeating its effects."""

    key: str | None = Field(
        description="What the DAG keys its effects by, so a rerun for the same key repeats none; None when it declares no key."
    )
    repeats: str | None = Field(
        description="Why a rerun repeats the DAG's effects; None when the DAG declares it does not."
    )
    step: str | None = Field(description="The step whose effects repeat; None when the DAG names none.")

    @model_validator(mode="after")
    def _a_step_repeats_for_a_reason(self) -> Rerun:
        if self.step is not None and self.repeats is None:
            raise ValueError("a step repeats for a reason, so `step` needs `repeats`")
        return self


class Dag(_Contract):
    """One DAG with its step graph and its latest run."""

    name: str = Field(description="The DAG's name, unique on its scheduler.")
    status: RunStatus = Field(description="The latest run's status (`not_started` before any run).")
    raw: str | None = Field(
        default=None, description="The engine's own status for the run when it differs from `status`, shown as is."
    )
    run_id: str = Field(alias="runId", description="The latest run's id; empty before any run.")
    started_at: str = Field(
        alias="startedAt",
        description="When the latest run started, ISO 8601 UTC (`2026-10-02T17:00:00Z`); empty before any run.",
    )
    finished_at: str = Field(
        alias="finishedAt",
        description="When the latest run ended, ISO 8601 UTC; empty while it runs or before any run.",
    )
    steps: tuple[Step, ...] = Field(description="The DAG's steps; empty when the scheduler cannot describe them.")
    schedule: tuple[str, ...] = Field(
        description="The cron expressions that start the DAG; empty when it only runs when asked for."
    )
    rerun: Rerun | None = Field(
        description="What the DAG declares about a rerun repeating its effects; None when it declares nothing, and the "
        "page then claims nothing."
    )
    active: tuple[ActiveRun, ...] = Field(
        default=(),
        description="Every run of the DAG that is running or queued now, longest-running first; empty when none "
        "is or the scheduler cannot list them.",
    )
    pool: str = Field(
        default="", description="The name of the concurrency `Pool` the DAG runs on; empty when it names none."
    )
    recent: tuple[RecentRun, ...] = Field(
        default=(),
        description="The DAG's runs of the last day with the parameters each started with and its per-step status, "
        "for the workflows a Board event cues or that write one; empty for any other or when the scheduler cannot "
        "list them.",
    )


class RecentRun(_Contract):
    """One run of a DAG within the last day, running or over, with the parameters it started with."""

    run_id: str = Field(alias="runId", description="The run's id.")
    task: str | None = Field(
        default=None,
        description="The Board task a `dag-run-task-<N>-<ts>` run id names (`TASK-N`); None for any other run.",
    )
    url: str = Field(default="", description="A link to the run in the scheduler's own page; empty when it has none.")
    status: RunStatus = Field(description="The run's status.")
    raw: str | None = Field(
        default=None, description="The engine's own status for the run when it differs from `status`, shown as is."
    )
    started_at: str = Field(
        alias="startedAt", description="When the run started, ISO 8601 UTC (`2026-10-02T17:00:00Z`)."
    )
    finished_at: str = Field(alias="finishedAt", description="When the run ended, ISO 8601 UTC; empty while it runs.")
    params: dict[str, str] = Field(
        description="The `KEY=value` parameters the run started with, by name; empty when it had none."
    )
    steps: dict[str, RunStatus] = Field(description="Each step the run reached by name with its status in this run.")
    pr: int | None = Field(
        default=None,
        ge=1,
        description="The pull request the run was started for; None when it was not started for one.",
    )
    commit: str | None = Field(
        default=None, description="The commit the run built, as the engine names it; None when it names none."
    )
    attempt: int | None = Field(
        default=None,
        ge=1,
        description="The attempt of the step the run is on (or failed on); None when the engine counts none.",
    )
    failure: str | None = Field(
        default=None, description="The last failure's message (the step's, or the run's); None when nothing failed."
    )


class ActiveRun(_Contract):
    """One run of a DAG that is running or queued now."""

    run_id: str = Field(alias="runId", description="The run's id.")
    url: str = Field(default="", description="A link to the run in the scheduler's own page; empty when it has none.")
    status: RunStatus = Field(description="The run's status: `running` or `queued`.")
    raw: str | None = Field(
        default=None, description="The engine's own status for the run when it differs from `status`, shown as is."
    )
    started_at: str = Field(
        alias="startedAt",
        description="When the run started, or was queued while it waits, ISO 8601 UTC (`2026-10-02T17:00:00Z`).",
    )
    step: str = Field(
        description="The step the run entered last among those running; empty while it is queued or between steps."
    )
    step_started_at: str = Field(
        alias="stepStartedAt", description="When the run entered `step`, ISO 8601 UTC; empty when `step` is."
    )
    steps: dict[str, RunStatus] = Field(description="Each of the DAG's steps by name with its status in this run.")
    task: str | None = Field(
        default=None, description="The Board task the run works on (`TASK-N`); None when it names none."
    )
    pr: int | None = Field(
        default=None,
        ge=1,
        description="The pull request the run was started for; None when it was not started for one.",
    )
    commit: str | None = Field(
        default=None, description="The commit the run built, as the engine names it; None when it names none."
    )
    attempt: int | None = Field(
        default=None,
        ge=1,
        description="The attempt of the step the run is on (or failed on); None when the engine counts none.",
    )
    failure: str | None = Field(
        default=None, description="The last failure's message (the step's, or the run's); None when nothing failed."
    )


class Pool(_Contract):
    """One concurrency pool: the cap on the runs that may execute at once, and the runs holding or awaiting it."""

    name: str = Field(description="The pool's name, unique on its scheduler; a DAG's `pool` names it.")
    cap: int = Field(ge=0, description="The most runs the pool lets execute at once.")
    running: int = Field(ge=0, description="The runs executing on the pool now.")
    queued: int = Field(ge=0, description="The runs waiting for the pool to have room.")


class RunEventsSink(Protocol):
    """Where a runs adapter's `follow(url, runs, log)` reports its one instance as the run and workflow events it observes,
    and says when it cannot read its scheduler.

    `emit` appends one `RunEvent` of the instance (its fields but `instance`) to the Run History in the transaction that
    publishes it; it is true when the store took it and false when it did not, and an adapter that is refused keeps what
    it last emitted, so its next reading emits the change again. `set_error` shows (or, with None, clears) why the
    scheduler cannot be read.
    """

    def emit(self, event: Mapping[str, Any]) -> bool: ...

    def set_error(self, error: str | None) -> None: ...


class RunEvent(_Contract):
    """One workflow run, or one step of it, starting or ending, or a workflow declared or changed; the `runs:events`
    entry's fields. A run's or step's entry may add the facts a Jobs row draws, each when known; a workflow's entry names
    no run and adds the facts of the workflow."""

    time: float = Field(ge=0, allow_inf_nan=False, description="When it happened, in epoch seconds.")
    event: Literal["StepStarted", "StepFinished", "WorkflowDeclared", "WorkflowChanged"] = Field(
        description="Whether the run or step started or finished, or the workflow was declared (it resets what it does not carry) or changed (it sets only what it carries)."
    )
    workflow: str = Field(min_length=1, description="The workflow's name, unique on its scheduler.")
    run_id: str = Field(default="", description="The run's id; empty for a workflow's entry, which names no run.")
    status: RunStatus | None = Field(
        default=None, description="The run's status, or the step's when `step` is set; absent for a workflow's entry."
    )
    step: str = Field(default="", description="The step this entry reports; empty when it reports the run itself.")
    depends: tuple[str, ...] = Field(
        default=(), description="Names of the steps `step` waits on; empty when it waits on none, and needs `step`."
    )
    instance: str = Field(
        default="",
        description="The runs adapter instance whose token pushed the entry over HTTP; empty for an entry a hook emitted.",
    )
    task: str | None = Field(default=None, description="The task key the run works on.")
    pr: int | None = Field(default=None, ge=1, description="The pull request number the run was started for.")
    commit: str | None = Field(default=None, description="The commit the run built.")
    attempt: int | None = Field(default=None, ge=1, description="Which attempt of its trigger the run is.")
    failure: str | None = Field(default=None, description="Why the run failed, in the engine's words.")
    url: str | None = Field(default=None, description="Where the engine shows the run.")
    raw: str | None = Field(
        default=None,
        description="The engine's own status of the run, or of the step when `step` is set; an entry without one leaves none.",
    )
    params: dict[str, str] | None = Field(default=None, description="The run's `KEY=value` parameters, by name.")
    started: float | None = Field(
        default=None,
        ge=0,
        allow_inf_nan=False,
        description="When the step started, in epoch seconds; a step's entry only.",
    )
    schedule: list[str] | None = Field(default=None, description="The cron expressions that start the workflow.")
    pool: str | None = Field(default=None, description="The concurrency pool the workflow runs on.")
    rerun: Rerun | None = Field(
        default=None, description="What the workflow declares about a rerun repeating its effects."
    )
    start_url: str | None = Field(default=None, description="The page where a run of the workflow starts.")

    @model_validator(mode="after")
    def _depends_names_a_step(self) -> Self:
        """The entry's parts fit its event: a run's or step's names the run and its status, a workflow's none of them,
        and `depends` needs a step."""
        if self.event in ("StepStarted", "StepFinished"):
            if not self.run_id or self.status is None:
                raise ValueError("a run's or step's entry needs run_id and status")
        elif self.run_id or self.status is not None or self.step:
            raise ValueError("a workflow's entry names no run, status or step")
        if self.depends and not self.step:
            raise ValueError("depends needs step")
        return self


class LaneEvent(_Contract):
    """One task entering a Board lane; the `board:lanes` entry's fields. It never carries a title, a description, a
    holder or any session detail."""

    task: str = Field(min_length=1, description="The task key that changed lane.")
    lane: str = Field(min_length=1, description="The id of the Board machine state the task entered.")
    time: float = Field(ge=0, allow_inf_nan=False, description="When the task entered the lane, in epoch seconds.")
    team: str = Field(
        default="",
        description="The task's team key; empty on an entry replayed from the history or recorded when a write moved the task.",
    )
    milestone: str = Field(default="", description="The task's milestone; empty when it has none.")
    labels: tuple[str, ...] = Field(default=(), description="The task's labels; empty when it has none.")
    profile: str = Field(
        default="",
        description="Read on an older entry only: the agent profile or person the task was routed to. Nothing writes it.",
    )
    assignee: str = Field(
        default="", description="The legacy name of `profile`, read on an entry an older instance wrote."
    )
    actor: str = Field(
        default="",
        description="Who made the move: the actor of the write the board's server recorded it from (`operator`, `agent`, "
        "`anonymous`, `<instance>/<workflow>` or `starpulse/task-actor`), or `external` for a change no such write made "
        "(a hand edit of the board, a board adapter that records at placement); empty on an entry that predates actors.",
    )
    session: str = Field(
        default="",
        description="The harness session that made the move, as its write named it; empty when it named none.",
    )
    harness: str = Field(
        default="",
        description="The harness (`claude-code`, or `claude` on an entry an older instance wrote) of that session; empty when the write named none.",
    )
    type: str = Field(default="", description="The task's type (`bug`, `story`); empty when it has none.")
    quiet: bool = Field(default=False, description="Whether the sessions holding the task are not told of the move.")


class VerdictEvent(_Contract):
    """One qa lens's verdict on a task in a round; the `task:verdicts` entry's fields. Every verdict is kept."""

    task: str = Field(min_length=1, description="The task key the lens judged.")
    lens: str = Field(min_length=1, description="The lens that judged it, such as `security`, `ux`, `ui` or `code`.")
    round: int = Field(ge=1, strict=True, description="The qa round the verdict belongs to, counted from 1.")
    outcome: Literal["PASS", "CHANGES"] = Field(
        description="`PASS` accepts the task; `CHANGES` asks for another round."
    )
    reason: str = Field(default="", description="Why the lens gave it; empty when none was given.")
    time: float = Field(ge=0, allow_inf_nan=False, description="When the verdict was given, in epoch seconds.")
    source: str = Field(default="", description="The producer that posted it through the CloudEvents ingest.")


class LinkRequest(_Contract):
    """A session's ask that the task actor link a pull request to its task; the `task:link-requests` entry's fields."""

    request: str = Field(min_length=1, description="The CloudEvent id of the ask, which the actor's answer names.")
    task: str = Field(min_length=1, description="The task key the session asks to link.")
    role: str = Field(
        default="", description="How the task relates to the url, such as `delivers`; empty when none was given."
    )
    url: str = Field(default="", description="The pull request's URL; empty when the ask named a `ref` instead.")
    ref: str = Field(
        default="", description="The pull request's ref (`change:<adapter>:<id>`); empty when the ask named a `url`."
    )
    session: str = Field(default="", description="The harness session that asked; empty when it named none.")
    harness: str = Field(
        default="",
        description="The harness (`claude-code`, or `claude` on an entry an older instance wrote) of that session; empty when none was named.",
    )
    time: float = Field(ge=0, allow_inf_nan=False, description="When the ask was received, in epoch seconds.")
    source: str = Field(default="", description="The producer that posted it through the CloudEvents ingest.")
    event: Literal["link-requested", "link-unrequested"] = Field(
        default="link-requested",
        description="`link-unrequested` asks to remove the link; an entry with none asks to write it.",
    )


class StartIntent(_Contract):
    """A hand-started session's intent to take its task; the `task:intents` entry's fields."""

    request: str = Field(min_length=1, description="The CloudEvent id of the intent, which the actor's answer names.")
    task: str = Field(min_length=1, description="The task key the session starts.")
    session: str = Field(
        min_length=1, description="The harness session id that starts it, which becomes the task's holder."
    )
    time: float = Field(ge=0, allow_inf_nan=False, description="When the intent was received, in epoch seconds.")
    source: str = Field(default="", description="The producer that posted it through the CloudEvents ingest.")


class SessionEndRequest(_Contract):
    """A signal that a task's session looks ready to end; the `task:session-ends` entry's fields."""

    request: str = Field(min_length=1, description="The CloudEvent id of the signal, which the actor's answer names.")
    task: str = Field(min_length=1, description="The task key whose session it is.")
    idle: bool = Field(
        strict=True,
        description="Whether the session is idle, a finished turn or a bare shell; false while it is mid-turn.",
    )
    operator_at: float | None = Field(
        default=None,
        strict=True,
        ge=0,
        allow_inf_nan=False,
        description="When the operator last wrote to the session, in epoch seconds; absent when they never did.",
    )
    time: float = Field(ge=0, allow_inf_nan=False, description="When the signal was received, in epoch seconds.")
    source: str = Field(default="", description="The producer that posted it through the CloudEvents ingest.")


class TaskMoment(_Contract):
    """A task Event raised for the policies bound to it; the `task:moments` entry's fields."""

    task: str = Field(
        min_length=1,
        description="The id of the task stream the Event belongs to: its key, or the minted id of a minted task.",
    )
    type: str = Field(min_length=1, description="The Event's type, such as `TaskKeyed`.")
    payload: dict[str, Any] = Field(description="The Event's payload.")
    version: int = Field(ge=1, description="The Event's version in its task's stream.")


class PrunedTasks(_Contract):
    """One batch of tasks the retention prune deleted; the `task:pruned` entry's fields. A run can write several."""

    tasks: list[str] = Field(min_length=1, description="The ids of the deleted tasks.")


class _Ref(_Contract):
    """What names a thing another system owns: its kind, the configured adapter instance, and an id the core never parses."""

    adapter: str = Field(
        description="The configured adapter instance that owns the thing and turns it to and from a URL."
    )
    id: str = Field(description="The thing's id within that adapter, opaque to StarPulse.")


class ChangeRef(_Ref):
    """A pull request (a change on a forge)."""

    kind: Literal["change"] = Field(default="change", description="The kind of thing named: a pull request.")


class CommitRef(_Ref):
    """A commit."""

    kind: Literal["commit"] = Field(default="commit", description="The kind of thing named: a commit.")


class PipelineRef(_Ref):
    """A CI pipeline run."""

    kind: Literal["pipeline"] = Field(default="pipeline", description="The kind of thing named: a CI pipeline run.")


class TestRef(_Ref):
    """A test module."""

    kind: Literal["test"] = Field(default="test", description="The kind of thing named: a test module.")


#: A reference written as `<kind>:<adapter instance>:<id>`: the core reads the kind and the instance, and only the owning
#: adapter parses the id.
RefKind = Literal["change", "commit", "session", "repository", "check", "pipeline", "test"]
REF_PATTERN = rf"^({'|'.join(get_args(RefKind))}):[a-z][a-z0-9-]*:.+$"
#: The most references one incident open cites.
MAX_CITES = 20


class SessionRef(_Ref):
    """A harness session: the harness is the adapter and the session's UUID is the id."""

    adapter: Harness = Field(description="The harness the session runs in.")
    id: SessionId = Field(description="The session's UUID.")

    kind: Literal["session"] = Field(default="session", description="The kind of thing named: a harness session.")


class PipelineWorkflow(_Contract):
    """One workflow of a pipeline."""

    name: str = Field(min_length=1, description="The workflow's name.")
    state: str = Field(
        min_length=1, description="The workflow's state in the CI server's words (`running`, `success`)."
    )


class PipelineEvent(_Contract):
    """One CI pipeline's state change; the `runs:pipelines` entry's fields."""

    repository: str = Field(min_length=1, description="The repository as `owner/name`.")
    number: int = Field(ge=1, description="The pipeline's number in its repository.")
    event: str = Field(min_length=1, description="What started the pipeline (`pull_request`, `push`, `cron`).")
    status: str = Field(min_length=1, description="The pipeline's status in the CI server's words.")
    commit: str = Field(min_length=1, description="The head commit the pipeline ran.")
    workflows: list[PipelineWorkflow] = Field(description="Its workflows, by name.")


class _Bridged(_Contract):
    event_id: str = Field(min_length=1, description="The log entry's unique id, which a subscriber dedupes on.")
    at: float = Field(ge=0, allow_inf_nan=False, description="When the log took the entry, in epoch seconds.")


class _LaneMessage(_Bridged):
    stream: Literal["board:lanes"] = Field(description="The log stream the entry came from.")
    fields: LaneEvent = Field(description="The entry's record.")


class _MachineMessage(_Bridged):
    stream: Literal["machine:events"] = Field(description="The log stream the entry came from.")
    fields: MachineEvent = Field(description="The entry's record.")


class _PipelineMessage(_Bridged):
    stream: Literal["runs:pipelines"] = Field(description="The log stream the entry came from.")
    fields: PipelineEvent = Field(description="The entry's record.")


class BridgeMessage(
    RootModel[Annotated[_LaneMessage | _MachineMessage | _PipelineMessage, Field(discriminator="stream")]]
):
    """One message the NATS bridge publishes: a `board:lanes`, `machine:events` or `runs:pipelines` log entry, its `fields` that stream's
    record. The bridge builds every message through this model, so a subscriber reads no shape it does not define."""


#: Each contract's model, by the name its checked-in schema file carries.
CONTRACTS: dict[str, type[BaseModel]] = {
    "board": BoardTask,
    "machine-events": MachineEvent,
    "run-events": RunEvent,
    "lane-events": LaneEvent,
    "pipeline-events": PipelineEvent,
    "verdict-events": VerdictEvent,
    "link-requests": LinkRequest,
    "start-intents": StartIntent,
    "session-end-requests": SessionEndRequest,
    "task-moments": TaskMoment,
    "pruned-tasks": PrunedTasks,
    "bridge-messages": BridgeMessage,
    "runs": Dag,
    "pools": Pool,
    "change-ref": ChangeRef,
    "commit-ref": CommitRef,
    "session-ref": SessionRef,
    "pipeline-ref": PipelineRef,
    "test-ref": TestRef,
}
#: The contract of each stream of the event log (`starpulse.event_log`), by the name `CONTRACTS` gives it: the
#: `fields` of an `Entry` read from that stream are a record of that model. A package test fails for a stream a
#: producer declares that is missing here.
EVENT_STREAMS: dict[str, str] = {
    "machine:events": "machine-events",
    "runs:events": "run-events",
    "runs:pipelines": "pipeline-events",
    "board:lanes": "lane-events",
    "task:verdicts": "verdict-events",
    "task:link-requests": "link-requests",
    "task:intents": "start-intents",
    "task:session-ends": "session-end-requests",
    "task:moments": "task-moments",
    "task:pruned": "pruned-tasks",
}
#: Each contract's JSON Schema, by the same names.
SCHEMAS: dict[str, dict] = {name: model.model_json_schema() for name, model in CONTRACTS.items()}
#: Where each schema is checked in: the folder of the context that owns it, else `contracts/schemas/`.
_OWNERS = {"board": "board", "lane-events": "board", "bridge-messages": "bridge"} | dict.fromkeys(
    ("run-events", "runs", "pools", "pipeline-events", "verdict-events"), "runs"
)
SCHEMA_PATHS: dict[str, Path] = {
    name: Path(__file__).parents[1] / _OWNERS.get(name, "contracts/schemas") / f"{name}.schema.json" for name in SCHEMAS
}
