"""A Board task as the page reads it: criteria, runs and the raw record."""

from typing import Any

from pydantic import AwareDatetime, Field

from starpulse.contracts.api._base import _Api
from starpulse.contracts.api.dto.machine import HeldNext
from starpulse.contracts.policies.guards import Move
from starpulse.contracts.tasks.classification import Size
from starpulse.contracts.tasks.events import StartCriteria
from starpulse.contracts.tasks.operator_ask import OperatorAsk, StuckMark
from starpulse.contracts.values.store_values import Activity, Proof
from starpulse.contracts.values.task_values import ProofKind

#: One trail step: `[state, event, dt]`, the first two indexes into the flow's `names`, `dt` the milliseconds since the
#: step before it (the epoch for the first). A third-party machine's step adds its entry's event_id, which names the
#: subject it moved.
TrailPoint = tuple[int, int, int] | tuple[int, int, int, str]


class Awaiting(_Api):
    """The event the task actor awaits for a held working task, which the card draws in place of an idle session."""

    event: str = Field(
        description="What ends the wait: `checks`, `pull request record`, `deliver machine`, `<machine> machine`, or "
        "`<account> reset · <when>` while the board pauses a task out of usage."
    )
    pr: int | None = Field(default=None, description="The pull request number the event is on; absent for a machine.")


class SessionActivity(_Api):
    """What a held working task's holder session is doing, as its hooks last told when the snapshot is drawn."""

    state: Activity = Field(
        description="`working` mid-turn, `idle` after a finished turn, `unknown` when no running session holds the task."
    )
    last_turn_at: str | None = Field(
        default=None,
        description="When the running turn started, or when an idle session's last turn ended, ISO 8601; absent when unknown.",
    )
    idle_s: int | None = Field(
        default=None, description="Seconds idle when the snapshot was drawn; present only when idle."
    )
    last_message: str | None = Field(
        default=None,
        description="The holder session's latest assistant message with text, cut to 2000 characters with an ellipsis; absent when it has not reported.",
    )
    last_message_at: str | None = Field(
        default=None, description="When `last_message` was written, ISO 8601; present with it."
    )
    session: str | None = Field(
        default=None,
        description="The holder session's local transcript id, the key its harness events carry; absent when no running session holds the task.",
    )


class TaskCriterion(_Api):
    """One acceptance criterion of a Board task and whether it is checked."""

    text: str = Field(description="What must be true, in words.")
    checked: bool = Field(description="Whether it is met.")


class CriterionPlace(_Api):
    """The criterion a struck one went to."""

    task: str | None = Field(None, description="The key of the task that holds it; null for the struck one's own task.")
    n: int = Field(description="Its number on that task.")


class CriterionEvidence(_Api):
    """Who or what met or struck a criterion, and when."""

    by: str = Field(
        description="`operator` for a sign-off, who posted the event, or the actor of the edit that struck it."
    )
    at: str = Field(description="When it was met or struck, as ISO 8601 in UTC.")
    refs: list[str] = Field(default_factory=list, description="The event ids or merged pull request pages that met it.")
    citation: str | None = Field(
        None, description="Where the operator wrote an approval given in words; null for none."
    )
    words: str | None = Field(
        None,
        description="The operator's own words of that approval, or what a word criterion was checked with; null for "
        "neither.",
    )
    to: CriterionPlace | None = Field(
        None,
        description="Where a struck criterion went: the one that rewrites it on its task or holds it on another. Null for one dropped.",
    )


class NumberedCriterion(TaskCriterion):
    """A checklist item with the number the board gave it, and what proves it."""

    n: int = Field(description="Its number in the task's list, from 1: the 2 of `PROJ-45#2`.")
    proof: Proof = Field(
        ProofKind.WORD, description="What proves it: the agent's `word`, an `event` or the operator's `sign-off`."
    )
    machine: str | None = Field(None, description="The machine of an `event` proof; null for any other proof.")
    event: str | None = Field(
        None, description="The event of that machine that meets an `event` proof; null for any other proof."
    )
    evidence: CriterionEvidence | None = Field(
        None, description="What met or struck it; null while open, or checked by word with no evidence."
    )


class TaskRun(_Api):
    """One scheduler run a task's id names, linked to the run's own page."""

    url: str
    status: str
    started_at: str = Field(alias="startedAt")


class HeldSkill(_Api):
    name: str = Field(description="The skill machine the task is in.")
    states: list[str] = Field(description="The skill machine's state ids, in declared order.")
    current: str | None = Field(default=None, description="The state the task holds in the skill machine.")
    next: HeldNext | None = Field(default=None, description="The edge the skill declares; null when none is declared.")


class Frozen(_Api):
    """The freeze the task actor holds a task in: who asked, when and why."""

    by: str = Field(description="Who asked for the freeze; empty when nobody was recorded.")
    at: str = Field(description="When it was frozen, as ISO 8601 text; empty when no time was kept.")
    reason: str = Field(description="Why it was frozen; empty when no reason was given.")


class RawTask(_Api):
    """A Backlog task. On the board its state is its lane; on every other machine, the state its latest machine event left it in."""

    id: str = Field(description="The task's key, such as `TASK-45`; `uuid` is the identity a rename never changes.")
    uuid: str = Field(default="", description="The task's stored UUID; empty for a task with none yet.")
    aliases: list[str] = Field(
        default_factory=list, description="The keys the task answered to before a rename: each still resolves."
    )
    title: str
    state: str
    model: str = Field(
        description="The class of model the task's sessions run on (`standard`, `deep`); empty when none."
    )
    effort: str = Field(default="", description="The effort the task's sessions run at; empty when none.")
    assignee: str | None = Field(
        default=None,
        description="The session that last claimed a Board task; empty when none has, absent off the Board.",
    )
    frozen: Frozen | None = Field(
        default=None, description="The freeze the task actor holds the task in; no move of it lands until it is lifted."
    )
    session_activity: SessionActivity | None = Field(
        default=None,
        description="What a held In Progress task's holder session is doing; absent off that lane or when unheld.",
    )
    awaiting: Awaiting | None = Field(
        default=None,
        description="The event the task actor awaits for a held In Progress task; null when it awaits none.",
    )
    blocked_reason: str | None = Field(
        default=None,
        description="Why a Board task's move is refused, held or flagged, saved by the task actor; null when nothing is.",
    )
    resume_held: bool | None = Field(
        default=None,
        description="The task actor holds an In Progress task's resume, for the scheduler's admission or an awaited event; "
        "null when it holds none.",
    )
    reply_owed: str | None = Field(
        default=None,
        description="The reply a send-back hold still waits on from an In Progress task's holder; null when none holds it.",
    )
    waiting_for_room: bool | None = Field(
        default=None,
        description="A card whose start or resume the task actor holds until there is room for its session; null otherwise.",
    )
    labels: list[str] | None = None
    dependencies: list[str] | None = Field(default=None, description="A task's dependencies, as task ids.")
    references: list[str] | None = Field(
        default=None,
        description="A task's references: the links and paths its record names, a pull request among them.",
    )
    prs: list[str] | None = Field(
        default=None,
        description="A task's pull requests: the pages of the changes it has a `delivers` or `cites` link to.",
    )
    delivered: list[str] | None = Field(default=None, description="A task's pull requests it has a `delivers` link to.")
    runs: list[TaskRun] | None = Field(
        default=None, description="A task's runs: those a runs adapter tags with its id."
    )
    task: str | None = Field(default=None, description="A machine's task: the id of the Backlog task its events name.")
    steps: int | None = None
    stored: dict[str, Any] | None = Field(
        default=None,
        description="A task's phase, substate, skill and open-dependency count, as its read-model row stores them.",
    )
    trail: list[TrailPoint] | None = Field(
        default=None, description="A machine task's steps, as points indexing the `names` of the flow or move delta."
    )
    active: float | None = None
    description: str | None = Field(default=None, description="A task's Backlog description.")
    milestone: str | None = Field(
        default=None, description="A Board task's milestone; empty or absent when it has none."
    )
    type: str | None = Field(default=None, description="A Board task's type; empty or absent when it has none.")
    impact: str | None = Field(
        default=None, description="A Board task's Impact (low, medium or high); empty or absent when it has none."
    )
    urgency: str | None = Field(
        default=None, description="A Board task's Urgency (low, medium or high); empty or absent when it has none."
    )
    tier: str | None = Field(
        default=None,
        description="A Board task's tier (regression, bug, standard or decide), derived from its `regression` label, type and kind; absent on a row an adapter does not tier.",
    )
    kind: str | None = Field(default=None, description="The kind of work a Board task is; absent until set.")
    size: Size | None = Field(default=None, description="A Board task's size in points; absent until set.")
    start_criteria: StartCriteria | None = Field(
        default=None,
        description="The events a Waiting Board task waits on, or an operator answer; absent off the Board.",
    )
    ask: OperatorAsk | None = Field(
        default=None, description="What a park for the operator asks, as four fields; absent until a park asks."
    )
    stuck: StuckMark | None = Field(
        default=None,
        description="The mark the task actor put on a Board task whose holder it gave up on, `ask` then being the mark's "
        "own; null or absent when the task is not stuck.",
    )
    source: str | None = Field(
        default=None,
        description="The key the producer filed a Board task under (`task create --source`); empty or absent when none.",
    )
    adr_needed: str | None = Field(
        default=None, description="Why a Board task needs an ADR; empty or absent when it needs none."
    )
    duplicate_search: str | None = Field(
        default=None, description="The queries a Board task's duplicate search ran; empty or absent when none."
    )
    duplicate_resolution: str | None = Field(
        default=None,
        description="How a Board task's duplicate search resolved its candidates; empty or absent when none.",
    )
    follows: str | None = Field(
        default=None, description="The id of the finished task a Board task follows up; empty or absent when none."
    )
    caused_by: str | None = Field(
        default=None,
        description="The task key or pull request (`owner/name#N`) that caused a Board task; empty or absent when none.",
    )
    criteria: list[NumberedCriterion] | None = Field(
        default=None, description="A Board task's acceptance criteria in file order; absent off the Board."
    )
    definition_of_done: list[NumberedCriterion] | None = Field(
        default=None, description="A Board task's Definition of Done items in file order; absent off the Board."
    )
    pause_reason: str | None = Field(
        default=None,
        description="Why a paused Board task waits for a person; empty when it is not paused, absent off the Board.",
    )
    readable: str | None = Field(
        default=None,
        description="The first `readable` guard rule a Board task's description breaks, with its line; empty when it "
        "reads well, absent off the Board.",
    )
    skill: HeldSkill | None = Field(
        default=None, description="The skill machine an In Progress task is held in; absent off the held view."
    )
    previous: str | None = Field(
        default=None, description="The Board lane the task left on its last move; absent before it has moved."
    )
    moves: dict[str, Move] | None = Field(
        default=None,
        description="The verdict on each Board column the task may move to, by state id; a snapshot keeps it for an active task only.",
    )
    entered: AwareDatetime | None = Field(
        default=None,
        description="When a Board task entered its lane; absent when the server holds no time for it.",
    )
    created: AwareDatetime | None = Field(
        default=None, description="When a Board task was created; null or absent when unknown."
    )
    updated_at: AwareDatetime | None = Field(
        default=None,
        description="When an open Board task was last written in any way; absent on a Done task's card.",
    )
    workable: bool | None = Field(default=None, description="Whether a Board task can be worked now.")
    workable_since: AwareDatetime | None = Field(
        default=None,
        description="When a workable Board task entered its lane: it has been workable since then.",
    )
