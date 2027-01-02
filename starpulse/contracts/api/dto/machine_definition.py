"""A machine document and the board policy's table rows, as a machine write takes them: `machine.schema.json` field by
field, and the policy tables' columns."""

from typing import Annotated, Literal

from pydantic import (
    AfterValidator,
    ConfigDict,
    Field,
    JsonValue,
    StrictBool,
    StrictFloat,
    StrictInt,
    StrictStr,
    model_validator,
)
from pydantic.json_schema import SkipJsonSchema

from starpulse.contracts.api._base import _Api, _Request
from starpulse.contracts.values.state_values import HarnessTool, MachineTypeName, StepKindName
from starpulse.contracts.values.task_values import Resolution

_NAME = r"^[A-Za-z][A-Za-z0-9_-]*$"
_WORDS = r"^[a-z][a-z0-9]*(-[a-z0-9]+)*$"
_EVENT = r"^[A-Za-z][A-Za-z0-9_]*$"
_IDENTIFIER = r"^([a-z][a-z0-9_]*|[A-Z][A-Z0-9_]*)$"
_UUID = r"^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$"
_RESERVED = ("event", "event_data", "machine", "model", "source", "state", "target", "transition")


def _unreserved(name: str) -> str:
    if name in _RESERVED:
        raise ValueError(f"{name} is a name the event carries itself")
    return name


Identifier = Annotated[str, Field(pattern=_IDENTIFIER)]
EventName = Annotated[str, Field(pattern=_EVENT)]
Text = Annotated[str, Field(min_length=1)]
Scalar = StrictBool | StrictInt | StrictFloat | StrictStr
#: A field name of the triggering event a guard matches, which is none of the names the event carries itself.
_Field = Annotated[str, Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]*$"), AfterValidator(_unreserved)]


class MachineClause(_Request):
    """One test of one field of the triggering event."""

    subject: Literal["event"]
    field: _Field
    op: Literal["is", "is_not", "in", "has", "all_match", "set", "unset"]
    value: Scalar | list[Scalar] | None = None


class MachineGuard(_Request):
    """One group of blocks: exactly one of `all`, `any` and `none`."""

    all_: list[MachineGuard | MachineClause] | None = Field(None, alias="all", min_length=1)
    any_: list[MachineGuard | MachineClause] | None = Field(None, alias="any", min_length=1)
    none_: list[MachineGuard | MachineClause] | None = Field(None, alias="none", min_length=1)

    @model_validator(mode="after")
    def _one(self) -> MachineGuard:
        if len(self.model_fields_set) != 1:
            raise ValueError("a group names exactly one of all, any and none")
        return self


class MachineCite(_Request):
    skill: Text
    quote: Text


class MachineTransition(_Request):
    from_: str | Annotated[list[str], Field(min_length=1)] = Field(alias="from")
    to: str
    if_: MachineGuard | None = Field(None, alias="if")
    unless: MachineGuard | None = None
    cite: MachineCite | None = None

    @model_validator(mode="after")
    def _from_once(self) -> MachineTransition:
        if isinstance(self.from_, list) and len(set(self.from_)) != len(self.from_):
            raise ValueError("from names a state once")
        return self


class MachineSle(_Request):
    days: Annotated[StrictInt, Field(ge=1)] | None = None
    grace_days: Annotated[StrictInt, Field(ge=1)]


class MachineState(_Request):
    initial: StrictBool | None = None
    final: StrictBool | None = None
    label: Text | None = None
    aliases: list[Text] | None = None
    priority: Annotated[StrictInt, Field(ge=0)] | None = None
    hidden: StrictBool | None = None
    sle: MachineSle | None = None
    role: Text | None = None
    outcome: Text | None = None
    pulls: Literal["ready", "resolved"] | None = None
    skill: Text | None = None
    tools: Annotated[list[HarnessTool], Field(min_length=1)] | None = None
    uuid: Annotated[str, Field(pattern=_UUID)] | None = None


class MachineWriter(_Request):
    actor: Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]+(/[A-Za-z0-9_./-]+)?$")]
    trigger: Text


class MachineSubmachine(_Request):
    state: Identifier
    machine: Text
    exits: dict[Identifier, EventName]
    routes: dict[Identifier, EventName] | None = None
    when: str | None = None
    skill: Text | None = None


class MachineRound(_Request):
    """What the Star Map reads off a machine: the event opening a lens round, each lens's start event, and event labels."""

    round: EventName | None = Field(
        None,
        description="The event that opens a round of the machine's lenses, and the only one that begins a finished task "
        "again; null when it has none.",
    )
    starts: dict[EventName, Identifier] | None = Field(
        None,
        min_length=1,
        description="Each event that starts a lens, to that lens, which is a state; null when none does.",
    )
    labels: dict[EventName, Text] | None = Field(
        None, min_length=1, description="The text the Star Map draws for an event, by event; null when it draws none."
    )


class MachineLaunch(_Request):
    skill: Text
    machine: Text | None = None


class MachineCue(_Request):
    event: EventName
    dag: Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]+/[A-Za-z0-9_./-]+$")]
    on: Text
    resolves: Literal[Resolution.FORCED, Resolution.NEXT]
    grace: Annotated[StrictInt, Field(ge=1)] | None = None


class MachineNext(_Request):
    kind: StepKindName = Field(description="What runs next: a `skill` or an `operation`.")
    name: Text = Field(description="The name of that skill or operation.")


class MachinePolicy(_Request):
    """Who may do what to a task beyond the moves its events allow, by role."""

    close_with_reason: list[Literal["operator", "actor", "holder", "non_holder", "anyone"]] | None = None

    @model_validator(mode="after")
    def _role_once(self) -> MachinePolicy:
        if self.close_with_reason and len(set(self.close_with_reason)) != len(self.close_with_reason):
            raise ValueError("close_with_reason names a role once")
        return self


class MachineViewList(_Request):
    path: Annotated[str, Field(pattern=r"^/api/")]
    filters: dict[str, Scalar | list[Text] | None] | None = Field(None, min_length=1)


class MachineView(_Request):
    """One Board file View: its Template, its list and detail reads and the machines its Card's status line shows."""

    template: Annotated[str, Field(pattern=_WORDS)]
    machines: Annotated[list[Annotated[str, Field(pattern=_WORDS)]], Field(min_length=1)] | None = None
    read: MachineViewList = Field(alias="list")
    detail: Annotated[str, Field(pattern=r"^/api/")]


class MachineDefinition(_Request):
    """A machine document: its states, the events that move a task between them, and what it declares around them."""

    name: Annotated[str, Field(pattern=_NAME)]
    source: Text | None = None
    type: MachineTypeName | None = None
    parents: list[Text] | None = None
    states: dict[Identifier, MachineState] = Field(min_length=1)
    events: dict[EventName, Annotated[list[MachineTransition], Field(min_length=1)]] = Field(min_length=1)
    migrations: dict[Identifier, Identifier] | None = None
    bindings: dict[str, str] | None = None
    writers: dict[EventName, Annotated[list[MachineWriter], Field(min_length=1)]] | None = None
    cues: Annotated[list[MachineCue], Field(min_length=1)] | None = None
    tiers: Annotated[list[Annotated[list[Identifier], Field(min_length=1)]], Field(min_length=1)] | None = None
    main_line: Annotated[list[Identifier], Field(min_length=1)] | None = None
    rests: Annotated[list[Identifier], Field(min_length=1)] | None = None
    submachines: Annotated[list[MachineSubmachine], Field(min_length=1)] | None = None
    next: MachineNext | None = None
    launches: dict[str, MachineLaunch] | None = Field(None, min_length=1)
    policy: MachinePolicy | None = None
    star_map: MachineRound | None = None
    unstepped: list[EventName] | None = Field(None, min_length=1)
    views: dict[Annotated[str, Field(pattern=_WORDS)], MachineView] | None = Field(None, min_length=1)

    def document(self) -> dict[str, JsonValue]:
        """The document as written: the keys the caller named, under their names in the file."""
        return self.model_dump(by_alias=True, exclude_unset=True)


class MachineLink(_Request):
    """One parent-state-to-child link: the `machine` at the other end, the parent's `state` the child runs in, the
    child final state to parent event `exits`, the non-final ones a sequence leaves from as `routes`, and the `when` and
    `skill` the parent's link names."""

    machine: str = Field(description="The name of the machine at the other end of the link.")
    state: str = Field(
        description="The parent's state the child runs in; empty for a parent the child names that holds no link to it."
    )
    exits: dict[str, str] = Field(
        {}, description="Each final state of the child, to the parent's event that leaves `state`; empty for none."
    )
    routes: dict[str, str] = Field(
        {},
        description="Each phase that may come next, to the parent's event that goes there instead of the exit's own; "
        "empty for none.",
    )
    when: str = Field("", description="What has to hold for the child to run there; empty when it always does.")
    skill: str = Field(
        "", description="The skill a session runs while the child does; empty when it has the child's own name."
    )


#: The types a machine declares: the Board, a phase linked from an in-progress state, or any other linked machine.
MachineType = MachineTypeName

#: What a machine's record and its row in a list both say of a field.
MACHINE_TYPE = (
    "What the machine is: a `machine` stands alone, a `phase machine` is a phase that a parent's state opens and whose "
    "exits move the parent, and a `sub-machine` is a procedure a parent's state opens that moves nothing there."
)
MACHINE_PARENTS = "The machines that run it, each with the state it runs under; empty when none does."
MACHINE_ARCHIVE_REASON = (
    "Why it was archived, in the words of who did; null while it is not, or when no reason was given."
)


class MachineDrawing(_Api):
    """Where the page places a machine, worked out once per version of the machines it is drawn from, so it can change
    while the machine's `hash` does not. Empty for a machine the Board does not draw."""

    model_config = ConfigDict(extra="forbid")

    levels: JsonValue = Field(
        None,
        description="The Board's or the phase machine's layouts, one for each canvas shape: where each state sits "
        "and how the paths run. Absent on any other machine.",
    )
    review: JsonValue = Field(None, description="The layout of the Board's review. Absent on any other machine.")
    steps: JsonValue = Field(
        None, description="The machine drawn alone, a sun for each state and a line for each pair it joins."
    )
    skills: JsonValue = Field(
        None, description="By phase, the skills the phase machine runs, a sun for each. Absent on any other machine."
    )


class MachineRecord(_Request):
    """A machine in the structured shape `GET /api/v1/machines/{name}` reads and the machine writes take: each state with
    its `id`, each transition and writer with its `event`, each launch with its `name`, the links both ways, and the
    Board's `layout`. `skill`, `starMap`, `unstepped`, `stateOnly` and `hash` are read only, `base` is written only."""

    id: Annotated[
        str | None,
        Field(
            description="The UUID of the machine's row; null for one the store holds no row of. Output only.",
            json_schema_extra={"readOnly": True, "format": "uuid"},
        ),
    ] = None
    name: Annotated[str, Field(pattern=_NAME, description="The machine's name, which no other machine has.")]
    type: MachineType = Field(description=MACHINE_TYPE)
    skill: Annotated[
        str,
        Field(
            description="The skill its first parent link runs it with; empty when no link names one.",
            json_schema_extra={"readOnly": True},
        ),
    ] = ""
    source: str = Field(
        "",
        description="The outside service whose events alone move it, such as GitHub; empty when StarPulse's own actors "
        "move it.",
    )
    states: list[dict[str, JsonValue]] = Field(
        description="Its states in order, each with its `id` and what the machine declares of it, such as its `label`."
    )
    transitions: list[dict[str, JsonValue]] = Field(
        description="Its moves, each an `event`, the state or states it leaves (`from`), the one it enters (`to`) and "
        "any condition on it."
    )
    writers: list[dict[str, JsonValue]] = Field(
        [],
        description="Who sends each event: the `event`, the `actor` and the `trigger` they send it through. An event "
        "not named here takes any actor.",
    )
    launches: list[dict[str, JsonValue]] = Field(
        [],
        description="The workflows that start a skill, each its `name`, the `skill` and the `machine` that skill draws, "
        "if it has one; empty when none does.",
    )
    parents: list[MachineLink] = Field(description=MACHINE_PARENTS)
    children: list[MachineLink] = Field(
        description="The machines that run under its states, each with that state; empty when none does."
    )
    layout: dict[str, JsonValue] = Field(
        {},
        description="How the Star Map draws it, as lists of state ids: `main_line` along its axis, `tiers` by stage and "
        "`rests` where a lifecycle ends. Empty when it declares none.",
    )
    next: MachineNext | SkipJsonSchema[None] = Field(
        None, description="What runs once the machine's skill finishes; absent when it names nothing."
    )
    star_map: MachineRound | SkipJsonSchema[None] = Field(
        None,
        alias="starMap",
        description="What the Star Map reads of its rounds and event names; absent when it declares none.",
        json_schema_extra={"readOnly": True},
    )
    unstepped: list[str] | SkipJsonSchema[None] = Field(
        None,
        description="The events that take no step of a task's path, though declared from where it stands; absent when "
        "it names none.",
        json_schema_extra={"readOnly": True},
    )
    state_only: bool | SkipJsonSchema[None] = Field(
        None,
        alias="stateOnly",
        description="True on a machine that keeps no history, so a thing on it has one history entry, where it is now; "
        "absent on any other.",
        json_schema_extra={"readOnly": True},
    )
    hash: Annotated[
        str | None,
        Field(
            description="The hash of the definition, which each change of it replaces; null when the store holds none.",
            json_schema_extra={"readOnly": True},
        ),
    ] = None
    etag: Annotated[
        str | None,
        Field(
            description="Covers the fields a caller can edit; null where the reply carries none.",
            json_schema_extra={"readOnly": True},
        ),
    ] = None
    archive_reason: Annotated[
        str | None,
        Field(alias="archiveReason", description=MACHINE_ARCHIVE_REASON, json_schema_extra={"readOnly": True}),
    ] = None
    base: Annotated[
        str,
        Field(
            description="On a write alone, the `hash` of the definition it changes; no read answers it.",
            json_schema_extra={"writeOnly": True},
        ),
    ] = ""
