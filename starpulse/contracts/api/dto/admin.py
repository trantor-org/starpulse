"""`/api/v1/admin`: every setting the Admin view governs, kept on the server so every device draws the same."""

from typing import Annotated, Any

from pydantic import AwareDatetime, Field, StrictFloat, StrictInt
from pydantic.json_schema import SkipJsonSchema

from starpulse.contracts.api._base import _Request
from starpulse.contracts.api.dto.scheduler import QuietHours
from starpulse.contracts.sessions.account_pick import AccountRule, OutOfUsage
from starpulse.contracts.sessions.harness import Harness
from starpulse.contracts.values.preference_values import (
    Clock,
    Density,
    KeepHours,
    KeepMode,
    OpensOn,
    SavedBg,
    SavedPack,
    Scale,
)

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
    opensOn: OpensOn = Field(default="star-map", description="The view an address with no `view` parameter opens.")
    density: Density = Field(
        default=Density.COMFORTABLE, description="How much space the page leaves around what it draws."
    )
    clock: Clock = Field(default="24", description="Whether times read on a 24-hour or a 12-hour clock.")


class Theme(_Request):
    """The color pack and background every device draws in, built in or imported; a write names only the fields that
    change, and `imported` whole."""

    pack: str = Field(default="starpulse", description="The id of a built-in pack or of an imported one.")
    background: str = Field(default="slate", description="The id of a built-in background or of an imported one.")
    imported: list[SavedPack | SavedBg] = Field(
        default_factory=list, description="The packs and backgrounds an operator imported."
    )


class DoneKeep(_Request):
    """How long one view keeps a Done card: until local midnight, for `hours`, or not at all. An open task always stays."""

    keep: KeepMode = Field(
        default=KeepMode.HOURS,
        description="How long a Done card stays: until local midnight (`midnight`), for `hours`, or not at all (`off`).",
    )
    hours: KeepHours = 24


class BoardKeeps(_Request):
    """How long each view keeps a Done card; a write names only the views and fields that change."""

    starmap: DoneKeep = Field(default_factory=DoneKeep, description="The Star Map's Done tasks.")
    kanban: DoneKeep = Field(default_factory=DoneKeep, description="The Kanban's Done column.")


class Admin(_Request):
    """`GET /api/v1/admin` answers every field; `PATCH /api/v1/admin` names only the fields that change and answers the whole
    record. `pauses` is the scheduler's to set and `timezone` the config's, so a write naming either is refused."""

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
    theme: Theme | None = Field(
        default=None, json_schema_extra=_never_null, description="The colors every device draws the page in."
    )
    prefs: Prefs | None = Field(
        default=None, json_schema_extra=_never_null, description="How every device draws the page, its colors aside."
    )
    board: BoardKeeps | None = Field(
        default=None, json_schema_extra=_never_null, description="How long each view keeps a Done card."
    )
    timezone: str | SkipJsonSchema[None] = Field(
        default=None,
        description="The IANA zone the board's day starts at midnight in, `[board] timezone` of `starpulse.toml`.",
        json_schema_extra={"readOnly": True},
    )


class AccountPick(_Request):
    """Which account takes the next session; a write names only what changes."""

    rule: AccountRule = Field(
        default=AccountRule.CLOSEST_REFRESH,
        description="closestRefresh takes an account with room under the preferred share of its usage, then the one "
        "whose week resets soonest. highWater takes the first listed account under `highWaterPercent`, then the next. "
        "roundRobin takes each account in turn. manualTarget takes `target`, and refuses the start when it is full.",
    )
    highWaterPercent: StrictInt = Field(
        default=95, ge=1, le=100, description="The mark for highWater. The other rules ignore it."
    )
    target: str = Field(default="", description="An account's name, required for manualTarget; empty names none.")
    outOfUsage: OutOfUsage = Field(
        default=OutOfUsage.SWITCH,
        description="What a task does when its account runs out of usage. SWITCH moves it to the next account with room, "
        "of its own harness and else of the selected one. PAUSE keeps it on its account until that usage resets.",
    )
