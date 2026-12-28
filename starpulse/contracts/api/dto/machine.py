"""The machines the page draws: states, transitions, writers and submachines."""


from pydantic import Field

from starpulse.contracts.api._base import _Api
from starpulse.contracts.values.state_values import StepKindName


class MachineState(_Api):
    id: str
    name: str
    initial: bool
    final: bool
    role: str | None = Field(
        default=None,
        description="The role key the machine declares the state, or `initial` or `final` for such a state that declares "
        "none; null when it declares none.",
    )
    priority: int = Field(
        default=0,
        description="Which state wins when a task's dependencies would put it in more than one: the higher number "
        "wins, a tie keeps the task where it is.",
    )
    hidden: bool = Field(
        default=False,
        description="Whether no lane, count or scheduler sees the state: the board draws no column for it.",
    )
    skill: str | None = Field(
        default=None, description="On a phase machine, the skill this phase runs, which its card names."
    )


class Cite(_Api):
    """The sentence of a skill that sends a session down a transition."""

    skill: str
    quote: str


class Transition(_Api):
    source: str
    target: str
    event: str
    cite: Cite | None = Field(
        default=None, description="The skill sentence that authorizes the transition; absent when its YAML cites none."
    )


class Writer(_Api):
    """Who fires a Board event: a runs workflow (by `<instance>/<workflow>` name), `operator` or `agent`."""

    actor: str
    trigger: str


class Submachine(_Api):
    """Where a Board state opens into another machine, and which Board event each inner final state fires."""

    state: str
    machine: str
    exits: dict[str, str]
    parent: str = Field(description="The machine the link opens under: `board`, or the machine whose `state` it hangs off.")
    when: str = Field(description="What has to hold for the inner machine to run under `state`; empty when always.")
    routes: dict[str, str] = Field(default_factory=dict, description="Inner event to the Board event it fires; empty when the link routes none.")
    skill: str = Field(default="", description="The skill a session runs while the inner machine does; empty when the link names none.")


class Launch(_Api):
    """A runs workflow's launch: the skill it starts and the machine that skill draws, null when it has none."""

    skill: str
    machine: str | None


class HeldNext(_Api):
    kind: StepKindName = Field(description="Whether the next edge runs a skill or an operation.")
    name: str = Field(description="The skill or operation the edge hands to.")


class Machine(_Api):
    source: str | None = Field(
        default=None,
        description='The third party whose events move this machine ("GitHub"); absent for a machine StarPulse\'s own '
        "actors move.",
    )
    states: list[MachineState]
    transitions: list[Transition]
    submachines: list[Submachine] | None = Field(
        default=None,
        description="The machines that open under this machine's states; the board's first is its In Progress delivery "
        "machine.",
    )
    launches: dict[str, Launch] | None = Field(
        default=None, description="Only the board machine: the skill machine each launching DAG starts."
    )
    writers: dict[str, list[Writer]] | None = Field(default=None, description="Its YAML-declared writers per event.")
    next: HeldNext | None = Field(
        default=None, description="The edge a finished skill hands to; null when the machine declares none."
    )
    dagActors: list[str] | None = Field(
        default=None, description="Only the board machine: the writers that are runs workflows."
    )
    mainLine: list[str] | None = Field(
        default=None, description="Only the board machine: the state ids along its axis, in order (New to Done)."
    )
    tiers: list[list[str]] | None = Field(
        default=None,
        description="Only the board machine: the state ids the Star Map draws at each stage, left to right, a tier's "
        "states stacked in its cell; a state no tier names is drawn with the tier at the mean of the tiers its "
        "transitions join it to, stacked in it or in a tier of its own after it, else in a tier of its own after the "
        "last, and with none the Board draws its own columns.",
    )
