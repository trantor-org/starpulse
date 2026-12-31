"""The settings a page puts: Admin's settings and the harness config."""

import functools
import logging
from collections.abc import Collection
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ValidationError

from starpulse.contracts.api.dto.admin import AccountPick, Admin, BoardKeeps, Prefs, Theme
from starpulse.contracts.api.dto.errors import (
    AdminUsage,
    HarnessesUsage,
    InvalidBody,
    InvalidSetting,
    NoDisplaySettings,
    NoHarnessConfig,
    NoScheduler,
    SelectedCannotStart,
)
from starpulse.contracts.api.dto.harnesses import Harnesses
from starpulse.contracts.api.dto.requests import HarnessesRequest
from starpulse.contracts.sessions.account_pick import AccountRule
from starpulse.contracts.values.store_values import Dimension
from starpulse.event_log.state.display_settings import DisplaySettings
from starpulse.event_log.state.settings import PreferencesRefused, UiPreferences
from starpulse.event_log.writer.client import WriteInvalid
from starpulse.harness.model.harnesses import CannotStart, HarnessError
from starpulse.harness.ports.kept_harnesses import KeptHarnesses
from starpulse.views.application.commands.guard import checked, invalid, may_write, source_refusal

if TYPE_CHECKING:  # annotation only: a runtime import would put the scheduler in the Delivery worker's import closure
    from starpulse.scheduler.ports.controls import SchedulerControls

logger = logging.getLogger(__name__)


_LIMIT_FIELDS: dict[str, str] = {"cpuLimit": Dimension.CPU, "memoryLimit": Dimension.MEMORY}
#: The fields a write may name but never null: each holds a value, and none clears it.
_VALUED = ("autopilot", "harness", "fullAccounts", "theme", "prefs", "board")
#: The fields a read answers and no write may name.
_READ_ONLY = {"pauses", "timezone"}


def _taken[M: BaseModel](model: type[M], what: str, source: str, raw: bytes) -> M:
    if not may_write(source):
        raise source_refusal(what, source)
    return checked(model, lambda: model.model_validate_json(raw, strict=True))


def _set_scheduler(request: Admin, runtime: SchedulerControls) -> None:
    named = request.model_fields_set
    try:  # the request model has refused every other bad value, so only a quiet-hours window can fail here, first
        if "quietHours" in named:
            quiet = request.quietHours
            runtime.set_window(None if quiet is None else quiet.model_dump())
        if "harness" in named:
            runtime.set_harness(request.harness)
        if "fullAccounts" in named:
            runtime.set_full_accounts(request.fullAccounts is True)
        if "sessionCap" in named:
            runtime.set_session_cap(request.sessionCap)
        if limits := {name: getattr(request, field) for field, name in _LIMIT_FIELDS.items() if field in named}:
            runtime.set_limits(limits)
    except ValueError as exc:
        raise InvalidSetting(error=str(exc)).refused() from exc
    if request.autopilot is not None:
        runtime.set_enabled(request.autopilot)


def _kept(store: DisplaySettings) -> tuple[Prefs, Theme, BoardKeeps]:
    kept = store.read()
    prefs = {"scale": kept.scale, "motion": kept.motion, "opensOn": kept.opens_on}
    prefs |= {"density": kept.density, "clock": kept.clock}
    keeps = {
        "starmap": {"keep": kept.starmap_keep, "hours": kept.starmap_hours},
        "kanban": {"keep": kept.kanban_keep, "hours": kept.kanban_hours},
    }
    return (
        Prefs.model_validate(prefs),
        Theme(pack=kept.theme_pack, background=kept.theme_background, imported=kept.theme_imported),
        BoardKeeps.model_validate(keeps),
    )


def display_choices(store: DisplaySettings | None) -> dict[str, Any]:
    """The `prefs`, `theme` and `board` of `GET /api/v1/admin`: the display choices the page's first draw is drawn by."""
    prefs, theme, board = _kept(store) if store is not None else (Prefs(), Theme(), BoardKeeps())
    return {"prefs": prefs.model_dump(), "theme": theme.model_dump(), "board": board.model_dump()}


def _pauses(runtime: SchedulerControls) -> dict[str, str]:
    pauses = runtime.served_status().get("pauses") or []
    return {p["harness"]: datetime.fromtimestamp(p["until"], UTC).isoformat().replace("+00:00", "Z") for p in pauses}


def _state(runtime: SchedulerControls, store: DisplaySettings, timezone: str) -> Admin:
    with store.holding():
        prefs, theme, board = _kept(store)
        return Admin.model_validate(
            {
                **runtime.settings(),
                "pauses": _pauses(runtime),
                "theme": theme.model_dump(),
                "prefs": prefs.model_dump(),
                "board": board.model_dump(),
                "timezone": timezone,
            }
        )


#: The `UiPreferences` field of each request field whose name differs.
_COLUMNS = {"opensOn": "opens_on", "pack": "theme_pack", "background": "theme_background", "imported": "theme_imported"}


def _named(part: BaseModel) -> dict[str, Any]:
    """Each field `part` names, with its value as JSON holds it."""
    return part.model_dump(mode="json", include=part.model_fields_set)


def _display(request: Admin) -> dict[str, Any]:
    """The `UiPreferences` fields `request` names, each with its value."""
    patch: dict[str, Any] = {}
    for part in (request.prefs, request.theme):
        if part is not None:
            patch |= {_COLUMNS.get(name, name): value for name, value in _named(part).items()}
    if (board := request.board) is not None:
        for view in board.model_fields_set:
            patch |= {f"{view}_{name}": value for name, value in _named(getattr(board, view)).items()}
    return patch


def _keep(store: DisplaySettings, patch: dict[str, Any], *, judge_only: bool) -> None:
    """`DisplaySettings.patch`, its refusal raised as the 422 of the row."""
    try:
        store.patch(patch, judge_only=judge_only)
    except ValidationError as error:
        raise invalid(error, UiPreferences) from error
    except (PreferencesRefused, WriteInvalid) as refused:
        raise InvalidBody(detail=refused.faults, model=UiPreferences.__name__).refused() from refused


def _put_admin(request: Admin, runtime: SchedulerControls, store: DisplaySettings, timezone: str) -> Admin:
    named = request.model_fields_set
    if not named or named & _READ_ONLY or any(getattr(request, field) is None for field in _VALUED if field in named):
        raise AdminUsage().refused()
    display = _display(request) if {"prefs", "theme", "board"} & named else None
    if display is not None:
        _keep(store, display, judge_only=True)  # judged before any setter
    _set_scheduler(request, runtime)
    if display is not None:
        _keep(store, display, judge_only=False)
    return _state(runtime, store, timezone)


def admin(
    source: str,
    method: str,
    raw: bytes,
    runtime: SchedulerControls | None,
    store: DisplaySettings | None,
    timezone: str = "UTC",
) -> Admin:
    """Read (`GET`) every setting the Admin view governs, or set (`PUT`) any of them, naming only the fields that
    change, for a browser at `source`; raises its `Refusal`.

    A read answers any address; a write answers only the `writers` networks. A body with anything wrong changes nothing.
    """
    if runtime is None or store is None:
        raise (NoScheduler() if runtime is None else NoDisplaySettings()).refused()
    if method == "PUT":
        return _put_admin(_taken(Admin, "Admin's settings", source, raw), runtime, store, timezone)
    return _state(runtime, store, timezone)


def _left_on(runtime: SchedulerControls, selected: str | None) -> str:
    """The harness a harnesses write leaves the scheduler on."""
    return selected or runtime.settings()["harness"]


def put_harnesses(
    source: str,
    raw: bytes,
    store: KeptHarnesses | None,
    runtime: SchedulerControls | None,
    model: type[HarnessesRequest] = HarnessesRequest,
) -> Harnesses:
    """Set the tiers and/or each named harness over the kept config, and the scheduler's harness for `selected`, and
    answer the whole config it keeps; raises its `Refusal`, as of a body that would leave a harness the harness rules
    refuse or the selected harness unable to start sessions, which changes nothing."""
    if store is None:
        raise NoHarnessConfig().refused()
    request = _taken(model, "The harness config", source, raw)
    if request.tiers is None and request.selected is None and request.harnesses is None:
        raise HarnessesUsage().refused()
    if request.selected is not None and runtime is None:
        raise NoScheduler().refused()
    stands = None
    if runtime is not None and (request.harnesses is not None or request.selected is not None):
        stands = functools.partial(_left_on, runtime, request.selected)
    named = [harness.model_dump(exclude_none=True) for harness in request.harnesses or ()]
    try:
        store.patch(request.tiers, named, request.selected, stands)
    except (CannotStart, WriteInvalid) as refused:
        if chosen := getattr(refused, "chosen", ""):
            raise SelectedCannotStart(chosen=chosen).refused() from refused
        raise InvalidSetting(error=str(refused)).refused() from refused
    except HarnessError as exc:
        raise InvalidSetting(error=str(exc)).refused() from exc
    if request.selected is not None and runtime is not None:
        try:  # reads the config just written, which the check above passed
            runtime.set_harness(request.selected)
        except ValueError as exc:
            raise InvalidSetting(error=str(exc)).refused() from exc
    return Harnesses.model_validate(store.current().as_json())


def account_pick(runtime: SchedulerControls | None) -> AccountPick:
    if runtime is None:
        raise NoScheduler().refused()
    kept = runtime.account_pick.get()
    return AccountPick(
        rule=kept.rule, highWaterPercent=kept.high_water_percent, target=kept.target, outOfUsage=kept.out_of_usage
    )


def put_account_pick(request: AccountPick, runtime: SchedulerControls | None, names: Collection[str]) -> AccountPick:
    """Keep what `request` names; a manual target, or a target it names, that is none of `names` raises a 422."""
    if runtime is None:
        raise NoScheduler().refused()
    kept = account_pick(runtime)
    named = request.model_fields_set
    rule = request.rule if "rule" in named else kept.rule
    target = request.target if "target" in named else kept.target
    if target not in names and (rule is AccountRule.MANUAL_TARGET or ("target" in named and target)):
        fault = {"type": "value_error", "loc": ("target",), "msg": f"{target!r} names no account", "input": target}
        raise InvalidBody(detail=[fault], model=AccountPick.__name__).refused()
    runtime.set_account_pick(
        rule=rule if "rule" in named else None,
        high_water_percent=request.highWaterPercent if "highWaterPercent" in named else None,
        target=target if "target" in named else None,
        out_of_usage=request.outOfUsage if "outOfUsage" in named else None,
    )
    return account_pick(runtime)
