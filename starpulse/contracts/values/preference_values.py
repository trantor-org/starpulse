"""What the page's preferences hold, as the API publishes it: the closed sets, the ranges and the saved themes."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, StrictFloat, StrictInt

from starpulse.contracts.values.store_values import Density, KeepMode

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
Clock = Literal["24", "12"]

KeepHours = Annotated[
    StrictInt | StrictFloat, Field(ge=1, le=720, description="How many hours a Done card stays, from 1 to 720.")
]


class _Closed(BaseModel):
    """A value the page sends and the server stores: a misspelt field is refused, not dropped."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class PackSource(_Closed):
    label: str = Field(description="Where the pack came from, in words the page shows.")


class Pack(_Closed):
    """A color pack as the page builds it: `c` the role colors, `r` each role's derivation (a color, or a mix of two derivations), `x` any extra tokens."""

    name: str = Field(description="The pack's name, as the page shows it.")
    vibe: str | None = Field(None, description="A line on how the pack feels; null when it has none.")
    src: PackSource | None = Field(None, description="Where it came from; null when that is not known.")
    c: dict[str, str] = Field(description="Its palette: each color's name, to the color as `#rrggbb`.")
    r: dict[str, JsonValue] = Field(
        description="Each status role, such as `ok` or `fail`, to its color: a palette name, a `#rrggbb`, or a mix of two "
        "of them and how far from the first to the second, 0 to 1."
    )
    x: dict[str, str] | None = Field(None, description="Any further page tokens it sets, by name; null for none.")


class SavedPack(_Closed):
    """A color pack an operator imported."""

    id: str = Field(description="The id a theme's `pack` names it by.")
    pack: Pack = Field(description="The pack itself.")


class SavedBg(_Closed):
    """A background an operator imported; `n` is its neutral colors by name."""

    id: str = Field(description="The id a theme's `background` names it by.")
    name: str = Field(description="The background's name, as the page shows it.")
    n: dict[str, str] = Field(description="Its neutral colors by name, such as `bg0` or `ink`, each as `#rrggbb`.")
