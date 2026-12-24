"""A machine document and the board policy's table rows, as a machine write takes them: `machine.schema.json` field by
field, and the policy tables' columns."""

from typing import Annotated, Literal, TypedDict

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
    with_config,
)
from pydantic.json_schema import SkipJsonSchema

from starpulse.contracts.api._base import _Api, _Request

_NAME = r"^[A-Za-z][A-Za-z0-9_-]*$"
_WORDS = r"^[a-z][a-z0-9]*(-[a-z0-9]+)*$"
_EVENT = r"^[A-Za-z][A-Za-z0-9_]*$"
_IDENTIFIER = r"^[a-z][a-z0-9_]*$"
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


class EventMatch(_Request):
    """How one event field is matched: exactly one of `equals`, `in` and `exists`."""

    equals: Scalar | None = None
    in_: list[Scalar] | None = Field(None, alias="in", min_length=1)
    exists: StrictBool | None = None

    @model_validator(mode="after")
    def _one(self) -> EventMatch:
        if len(self.model_fields_set) != 1:
            raise ValueError("a match names exactly one of equals, in and exists")
        return self


class MachineGuard(_Request):
    when: dict[_Field, EventMatch] = Field(min_length=1)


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
    role: Literal["ready", "waiting", "working", "review", "attention", "done"] | None = None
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

    round: EventName | None = None
    starts: dict[EventName, Identifier] | None = Field(None, min_length=1)
    labels: dict[EventName, Text] | None = Field(None, min_length=1)


class MachineLaunch(_Request):
    skill: Text
    machine: Text | None = None


class MachineCue(_Request):
    event: EventName
    dag: Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]+/[A-Za-z0-9_./-]+$")]
    on: Text
    resolves: Literal["forced", "next"]
    grace: Annotated[StrictInt, Field(ge=1)] | None = None


class MachineNext(_Request):
    kind: Literal["skill", "operation"]
    name: Text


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
    type: Literal["machine", "phase machine", "sub-machine"] | None = None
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
    views: dict[Annotated[str, Field(pattern=_WORDS)], MachineView] | None = Field(None, min_length=1)

    def document(self) -> dict[str, JsonValue]:
        """The document as written: the keys the caller named, under their names in the file."""
        return self.model_dump(by_alias=True, exclude_unset=True)


class MachineLink(_Request):
    """One parent-state-to-child link: the `machine` at the other end, the parent's `state` the child runs in, the
    child final state to parent event `exits`, the non-final ones a sequence leaves from as `routes`, and the `when` and
    `skill` the parent's link names."""

    machine: str
    state: str
    exits: dict[str, str] = {}
    routes: dict[str, str] = {}
    when: str = ""
    skill: str = ""


#: The types a machine declares: the Board, a phase linked from an in-progress state, or any other linked machine.
MachineType = Literal["machine", "phase machine", "sub-machine"]


class LedgerPlace(_Api):
    """Where one state sits on the Star Map's machine screen, before the page scales it to its canvas."""

    model_config = ConfigDict(extra="forbid")

    column: int = Field(..., description="Its breadth-first depth from the initial state, from 0.")
    row: int = Field(..., description="0 on the main line, below zero above it, above zero below it.")
    inColumn: int = Field(..., description="How many states share its column, itself included.")
    sides: list[Literal["above", "below", "right", "left"]] = Field(
        ..., description="The sides of the state its name tries, in order."
    )


@with_config(ConfigDict(extra="forbid"))
class MachineGeometry(TypedDict, total=False):
    """A machine's computed layout: every machine's `ledger` by state id, the Board's and the phase machine's `levels`
    and the Board's `review`. A single machine's read, never a list's, also holds its `steps` as suns and the phase
    machine's `skills` screens by phase."""

    levels: JsonValue
    review: JsonValue
    steps: JsonValue
    skills: JsonValue
    ledger: dict[str, LedgerPlace]


class MachineRecord(_Request):
    """A machine in the structured shape `GET /api/machines/{name}` reads and the machine writes take: each state with
    its `id`, each transition and writer with its `event`, each launch with its `name`, the links both ways, and the
    Board's `layout`. `skill`, `starMap`, `hash` and `geometry` are read only, `base` is written only."""

    name: Annotated[str, Field(pattern=_NAME)]
    type: MachineType
    skill: Annotated[str, Field(json_schema_extra={"readOnly": True})] = ""
    source: str = ""
    states: list[dict[str, JsonValue]]
    transitions: list[dict[str, JsonValue]]
    writers: list[dict[str, JsonValue]] = []
    launches: list[dict[str, JsonValue]] = []
    parents: list[MachineLink]
    children: list[MachineLink]
    layout: dict[str, JsonValue] = {}
    next: MachineNext | SkipJsonSchema[None] = None
    star_map: MachineRound | SkipJsonSchema[None] = Field(None, alias="starMap", json_schema_extra={"readOnly": True})
    hash: Annotated[str | None, Field(json_schema_extra={"readOnly": True})] = None
    etag: Annotated[
        str | None,
        Field(description="Covers the fields a caller can edit.", json_schema_extra={"readOnly": True}),
    ] = None
    base: Annotated[str, Field(json_schema_extra={"writeOnly": True})] = ""
    geometry: Annotated[
        MachineGeometry,
        Field(
            default_factory=MachineGeometry,
            json_schema_extra={"readOnly": True},
            description="D8: the machine's computed layout: its `ledger` (each state's column, row and name sides) and "
            "the Board's and the phase machine's `levels` (state places, tier grid, zoom per line count, path routes), "
            "computed once per version of the machines it is worked out from, so it can change while this machine's "
            "`hash` does not. A single machine's read, never a list's, also holds its `steps` (a sun a state and a line "
            "a joined pair) and the phase machine's `skills` (a sun a skill, by phase).",
        ),
    ]
