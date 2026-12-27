"""What the page's preferences hold, as the API publishes it: the closed sets, the ranges and the saved themes."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, StrictFloat, StrictInt

__all__ = [
    "Clock",
    "Density",
    "KeepHours",
    "KeepMode",
    "OpensOn",
    "Pack",
    "PackSource",
    "SavedBg",
    "SavedPack",
    "Scale",
]

Scale = Annotated[
    StrictInt,
    Field(ge=85, le=150, multiple_of=5, description="The font size in percent of the design size, in steps of 5."),
]
OpensOn = Literal["star-map", "kanban"]
Density = Literal["comfortable", "compact"]
Clock = Literal["24", "12"]

KeepMode = Literal["midnight", "hours", "off"]
KeepHours = Annotated[
    StrictInt | StrictFloat, Field(ge=1, le=720, description="How many hours a Done card stays, from 1 to 720.")
]


class _Closed(BaseModel):
    """A value the page sends and the server stores: a misspelt field is refused, not dropped."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class PackSource(_Closed):
    label: str


class Pack(_Closed):
    """A color pack as the page builds it: `c` the role colors, `r` each role's derivation (a color, or a mix of two derivations), `x` any extra tokens."""

    name: str
    vibe: str | None = None
    src: PackSource | None = None
    c: dict[str, str]
    r: dict[str, JsonValue]
    x: dict[str, str] | None = None


class SavedPack(_Closed):
    """A color pack an operator imported."""

    id: str
    pack: Pack


class SavedBg(_Closed):
    """A background an operator imported; `n` is its neutral colors by name."""

    id: str
    name: str
    n: dict[str, str]
