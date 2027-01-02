"""The operator settings StarPulse keeps: the scheduler's, the page's and the harness config, one model for each table.

`scheduler_settings` and `ui_preferences` hold one row each; `harness_config` one row per harness. A column is a field
of its model, a closed set of values a `Literal` or an enum, so the table refuses what the model does; the page's row
is the exception, whose values `starpulse-contracts` judges and whose API types are in `contracts.values.preference_values`.
"""

import json
import re
from collections.abc import Mapping
from typing import Annotated, Any, Self
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import _starpulse_contracts
from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictFloat,
    StrictInt,
    model_validator,
)

from starpulse.contracts.sessions.account_pick import AccountRule, OutOfUsage
from starpulse.contracts.sessions.harness import Harness, HarnessName
from starpulse.contracts.values.preference_values import (
    SavedBg,
    SavedPack,
)
from starpulse.contracts.values.store_values import Density, KeepMode, UsagePeriod

_CLOCK = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")
Percent = Annotated[StrictFloat | StrictInt, Field(gt=0, le=100)]


class _Row(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True)


class SchedulerSettings(_Row):
    """What an operator sets on the scheduler, the one row of `scheduler_settings`; a store with none holds the defaults,
    which admit nothing."""

    enabled: StrictBool = False
    enabled_on: AwareDatetime | None = Field(default=None, description="When `enabled` last changed.")
    full_accounts: StrictBool = False
    account_rule: AccountRule = AccountRule.CLOSEST_REFRESH
    account_high_water_percent: Annotated[StrictInt, Field(ge=1, le=100)] = 95
    account_target: str = Field(default="", description="An account's name, empty for none.")
    account_turn: str = Field(default="", description="The account round robin took last.")
    account_out_of_usage: OutOfUsage = OutOfUsage.SWITCH
    harness: HarnessName = Harness.CLAUDE_CODE
    session_cap_claude_code: Annotated[StrictInt, Field(gt=0)] | None = None
    session_cap_cursor: Annotated[StrictInt, Field(gt=0)] | None = None
    session_cap_grok: Annotated[StrictInt, Field(gt=0)] | None = None
    quiet_start: str | None = Field(default=None, description="`HH:MM` on the wall clock of `quiet_timezone`.")
    quiet_end: str | None = Field(
        default=None, description="`HH:MM`, before `quiet_start` when the window passes midnight."
    )
    quiet_timezone: str | None = Field(default=None, description="An IANA zone name such as Europe/Berlin.")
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


class PreferencesRefused(ValueError):
    """A preference row the write rules refuse; `faults` holds each as Pydantic reports a fault."""

    def __init__(self, faults: list[dict[str, Any]]) -> None:
        super().__init__(faults[0]["msg"])
        self.faults = faults


class UiPreferences(_Row):
    """How every device draws the page, the one row of `ui_preferences`: the Admin display choices, the theme and how long
    each view keeps a Done card. A field holds its column's type; `starpulse-contracts` owns what a value may be, so a
    row from outside is read with `judged`."""

    scale: StrictInt = 100
    motion: StrictBool = True
    opens_on: str = "star-map"
    density: str = Density.COMFORTABLE
    clock: str = "24"
    theme_pack: str = Field(default="starpulse", description="A built-in pack's id or an imported pack's.")
    theme_background: str = Field(default="slate", description="A built-in background's id or an imported one's.")
    theme_imported: list[SavedPack | SavedBg] = Field(default_factory=list)
    starmap_keep: str = KeepMode.HOURS
    starmap_hours: StrictInt | StrictFloat = 24
    kanban_keep: str = KeepMode.HOURS
    kanban_hours: StrictInt | StrictFloat = 24

    @classmethod
    def judged(cls, row: Mapping[str, Any]) -> Self:
        """`row` as the page's preferences; a value the write rules refuse raises `PreferencesRefused`."""
        kept = cls.model_validate(row)
        if faults := json.loads(_starpulse_contracts.preference_faults(kept.model_dump_json())):
            raise PreferencesRefused(faults)
        return kept


class TierSpec(BaseModel):
    """What one tier runs on a harness: its model, the efforts it takes and, per effort, a model and a run effort."""

    model_config = ConfigDict(extra="forbid")

    model: str = Field(min_length=1)
    efforts: list[str]
    models: dict[str, str] | None = None
    run_efforts: dict[str, str] | None = None


class HarnessConfig(_Row):
    """One harness's row of `harness_config`: whether a session can start on it and what each tier runs there."""

    harness: HarnessName
    label: str
    sessions: StrictBool
    reason: str | None = Field(default=None, description="Why no session can start, when `sessions` is false.")
    tiers: dict[str, TierSpec]
    usage_period: UsagePeriod | None = None
    reset_day: Annotated[StrictInt, Field(ge=1, le=31)] | None = None
