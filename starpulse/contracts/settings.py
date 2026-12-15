"""The operator settings StarPulse keeps: the scheduler's, the page's and the harness config, one model for each table.

`scheduler_settings` and `ui_preferences` hold one row each; `harness_config` one row per harness. A column is a field
of its model, a closed set of values a `Literal` or an enum, so the table refuses what the model does.
"""

import re
from typing import Annotated, Literal, Self
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    StrictBool,
    StrictFloat,
    StrictInt,
    model_validator,
)

from starpulse.contracts.harness import Harness

Scale = Annotated[
    StrictInt,
    Field(ge=85, le=150, multiple_of=5, description="The font size in percent of the design size, in steps of 5."),
]
OpensOn = Literal["constellation", "kanban"]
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


#: The color packs the page builds in; an imported pack takes the id of its `theme_imported` entry.
BUILTIN_PACKS = (
    "starpulse",
    "catppuccin",
    "rosepine",
    "gruvbox",
    "solarized",
    "nord",
    "everforest",
    "tokyonight",
    "flexoki",
)
BUILTIN_BACKGROUNDS = ("slate",)

_CLOCK = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")
Percent = Annotated[StrictFloat | StrictInt, Field(gt=0, le=100)]


class _Row(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True)


class SchedulerSettings(_Row):
    """What an operator sets on the scheduler, the one row of `scheduler_settings`; a store with none holds the defaults,
    which admit nothing."""

    enabled: StrictBool = False
    enabled_at: AwareDatetime | None = Field(default=None, description="When `enabled` last changed.")
    full_accounts: StrictBool = False
    harness: Harness = Harness.CLAUDE_CODE
    session_cap_claude_code: Annotated[StrictInt, Field(gt=0)] | None = None
    session_cap_cursor: Annotated[StrictInt, Field(gt=0)] | None = None
    quiet_start: str | None = Field(default=None, description="`HH:MM` on the wall clock of `quiet_timezone`.")
    quiet_end: str | None = Field(
        default=None, description="`HH:MM`, before `quiet_start` when the window passes midnight."
    )
    quiet_timezone: str | None = Field(default=None, description="An IANA zone name such as America/Phoenix.")
    cpu_limit: Percent | None = None
    memory_limit: Percent | None = None

    @model_validator(mode="after")
    def _quiet_window(self) -> Self:
        window = (self.quiet_start, self.quiet_end, self.quiet_timezone)
        if all(part is None for part in window):
            return self
        if any(part is None for part in window):
            raise ValueError("quiet hours need a start, an end and a timezone together")
        if not (_CLOCK.match(self.quiet_start or "") and _CLOCK.match(self.quiet_end or "")):
            raise ValueError("quiet hours start and end must be times of day as HH:MM")
        if self.quiet_start == self.quiet_end:
            raise ValueError("quiet hours start and end must differ")
        try:
            ZoneInfo(self.quiet_timezone or "")
        except ZoneInfoNotFoundError, ValueError:
            raise ValueError("quiet hours timezone must be an IANA zone name") from None
        return self

    def session_cap(self, harness: str) -> int | None:
        """The cap an operator set for `harness`, or None when `starpulse.toml`'s holds."""
        return getattr(self, f"session_cap_{Harness(harness).name.lower()}")


class UiPreferences(_Row):
    """How every device draws the page, the one row of `ui_preferences`: the Admin display choices, the theme and how long
    each view keeps a Done card."""

    scale: Scale = 100
    motion: StrictBool = True
    opens_on: OpensOn = "constellation"
    density: Density = "comfortable"
    clock: Clock = "24"
    theme_pack: str = Field(default="starpulse", description="A built-in pack's id or an imported pack's.")
    theme_background: str = Field(default="slate", description="A built-in background's id or an imported one's.")
    theme_imported: list[SavedPack | SavedBg] = Field(default_factory=list)
    starmap_keep: KeepMode = "hours"
    starmap_hours: KeepHours = 24
    kanban_keep: KeepMode = "hours"
    kanban_hours: KeepHours = 24

    @model_validator(mode="after")
    def _chosen_theme_exists(self) -> Self:
        packs = {each.id for each in self.theme_imported if isinstance(each, SavedPack)}
        backgrounds = {each.id for each in self.theme_imported if isinstance(each, SavedBg)}
        if self.theme_pack not in {*BUILTIN_PACKS, *packs}:
            raise ValueError(f"theme_pack must be a built-in pack or an imported one; got {self.theme_pack!r}")
        if self.theme_background not in {*BUILTIN_BACKGROUNDS, *backgrounds}:
            raise ValueError(
                f"theme_background must be a built-in background or an imported one; got {self.theme_background!r}"
            )
        return self


class TierSpec(BaseModel):
    """What one tier runs on a harness: its model, the efforts it takes and, per effort, a model and a run effort."""

    model_config = ConfigDict(extra="forbid")

    model: str = Field(min_length=1)
    efforts: list[str]
    models: dict[str, str] | None = None
    run_efforts: dict[str, str] | None = None


class HarnessConfig(_Row):
    """One harness's row of `harness_config`: whether a session can start on it and what each tier runs there."""

    harness: Harness
    label: str
    sessions: StrictBool
    reason: str | None = Field(default=None, description="Why no session can start, when `sessions` is false.")
    tiers: dict[str, TierSpec]
