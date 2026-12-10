"""`/api/admin`: every setting the Admin view governs, kept on the server so every device draws the same."""

from typing import Annotated, Any, Literal

from pydantic import AwareDatetime, Field, JsonValue, StrictFloat, StrictInt
from pydantic.json_schema import SkipJsonSchema

from starpulse.contracts.api._base import _Request
from starpulse.contracts.api.dto.scheduler import QuietHours
from starpulse.contracts.harness import Harness

Scale = Annotated[
    StrictInt,
    Field(ge=85, le=150, multiple_of=5, description="The font size in percent of the design size, in steps of 5."),
]
OpensOn = Literal["constellation", "kanban"]
Density = Literal["comfortable", "compact"]
Clock = Literal["24", "12"]
Percent = Annotated[StrictFloat, Field(gt=0, le=100)]


def _never_null(schema: dict[str, Any]) -> None:
    # A field a write may name but never null: its schema offers no null, and its type stays a plain optional so a
    # refusal names the field's path with no union member in it.
    schema.update(*(branch for branch in schema.pop("anyOf") if branch != {"type": "null"}))


class Prefs(_Request):
    """How every device draws the page; a write names only the fields that change."""

    scale: Scale = 100
    motion: bool = Field(
        default=True, description="Off stills CSS animation and transitions and slows the Star Map's frame loop."
    )
    opensOn: OpensOn = Field(default="constellation", description="The view an address with no `view` parameter opens.")
    density: Density = "comfortable"
    clock: Clock = "24"


class PackSource(_Request):
    label: str


class Pack(_Request):
    """A color pack as the page builds it: `c` the role colors, `r` each role's derivation (a color, or a mix of two derivations), `x` any extra tokens."""

    name: str
    vibe: str | None = None
    src: PackSource | None = None
    c: dict[str, str]
    r: dict[str, JsonValue]
    x: dict[str, str] | None = None


class SavedPack(_Request):
    """A color pack an operator imported."""

    id: str
    pack: Pack


class SavedBg(_Request):
    """A background an operator imported; `n` is its neutral colors by name."""

    id: str
    name: str
    n: dict[str, str]


class Theme(_Request):
    """The color pack and background every device draws in, built in or imported; a write names only the fields that
    change, and `imported` whole."""

    pack: str = Field(default="starpulse", description="The id of a built-in pack or of an imported one.")
    background: str = Field(default="slate", description="The id of a built-in background or of an imported one.")
    imported: list[SavedPack | SavedBg] = Field(
        default_factory=list, description="The packs and backgrounds an operator imported."
    )


KeepMode = Literal["midnight", "hours", "off"]
KeepHours = Annotated[
    StrictInt | StrictFloat, Field(ge=1, le=720, description="How many hours a Done card stays, from 1 to 720.")
]


class ViewKeep(_Request):
    """How long one view keeps a Done card: until local midnight, for `hours`, or not at all. An open task always stays."""

    keep: KeepMode = "hours"
    hours: KeepHours = 24


class Board(_Request):
    """How long each view keeps a Done card; a write names only the views and fields that change."""

    starmap: ViewKeep = Field(default_factory=ViewKeep, description="The Star Map's Done tasks.")
    kanban: ViewKeep = Field(default_factory=ViewKeep, description="The Kanban's Done column.")


class Admin(_Request):
    """`GET /api/admin` answers every field; `PUT /api/admin` names only the fields that change and answers the whole
    record. `pauses` is the scheduler's to set, so a write naming it is refused."""

    autopilot: bool | None = Field(
        default=None, json_schema_extra=_never_null, description="On, the scheduler admits tasks."
    )
    harness: Harness | None = Field(
        default=None, json_schema_extra=_never_null, description="The harness the scheduler starts sessions on."
    )
    fullAccounts: bool | None = Field(
        default=None,
        json_schema_extra=_never_null,
        description="On, Claude sessions start on an account at its usage cap when none is under it; off, they are refused there.",
    )
    quietHours: QuietHours | None = Field(
        default=None, description="When the scheduler admits nothing; null when no window holds."
    )
    sessionCap: StrictInt | None = Field(
        default=None,
        gt=0,
        description="The selected harness's session cap, a whole number above zero; null means `starpulse.toml`'s holds.",
    )
    cpuLimit: Percent | None = Field(
        default=None,
        description="The cpu limit in percent, above 0 and at most 100; null means `starpulse.toml`'s holds.",
    )
    memoryLimit: Percent | None = Field(
        default=None,
        description="The memory limit in percent, above 0 and at most 100; null means `starpulse.toml`'s holds.",
    )
    pauses: dict[str, AwareDatetime] | SkipJsonSchema[None] = Field(
        default=None,
        description="Each paused harness's name to the time its admission resumes, after a usage or credit limit.",
        json_schema_extra={"readOnly": True},
    )
    theme: Theme | None = Field(default=None, json_schema_extra=_never_null)
    prefs: Prefs | None = Field(default=None, json_schema_extra=_never_null)
    board: Board | None = Field(default=None, json_schema_extra=_never_null)
