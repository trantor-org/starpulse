"""The settings a page puts: Admin's settings and the harness config."""

import logging
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from pydantic import BaseModel

from starpulse.board.adapters.display_settings import DisplaySettings
from starpulse.contracts.api.dto.admin import Admin, Board, Prefs, Theme, ViewKeep
from starpulse.contracts.api.dto.errors import refusal
from starpulse.contracts.api.dto.harnesses import Harnesses
from starpulse.contracts.api.dto.requests import HarnessesRequest
from starpulse.contracts.settings import UiPreferences
from starpulse.harness_telemetry.adapters.outbound.harness_settings import HarnessSettings
from starpulse.harness_telemetry.model.harnesses import HarnessError, parse_harnesses
from starpulse.views.application.commands.guard import checked, may_write, source_refusal

if TYPE_CHECKING:  # annotation only: a runtime import would put the scheduler in the Delivery worker's import closure
    from starpulse.scheduler.adapters.remote import Remote
    from starpulse.scheduler.adapters.runtime import Runtime

logger = logging.getLogger(__name__)


_ADMIN_USAGE = (
    'admin takes any of {"autopilot": true|false, "harness": "<name>", "fullAccounts": true|false, '
    '"quietHours": {"start", "end", "timezone"}|null, '
    '"sessionCap": <whole number above zero>|null, "cpuLimit": <percent above 0, at most 100>|null, '
    '"memoryLimit": <percent above 0, at most 100>|null, "theme": {"pack", "background", "imported"}, '
    '"prefs": {"scale", "motion", "opensOn", "density", "clock"}, '
    '"board": {"starmap"|"kanban": {"keep": "midnight"|"hours"|"off", "hours": <1 to 720>}}}; pauses are the scheduler\'s to set'
)
_LIMIT_FIELDS = {"cpuLimit": "cpu", "memoryLimit": "memory"}
#: The fields a write may name but never null: each holds a value, and none clears it.
_VALUED = ("autopilot", "harness", "fullAccounts", "theme", "prefs", "board")


def _taken[M: BaseModel](model: type[M], what: str, source: str, raw: bytes) -> M:
    if not may_write(source):
        raise source_refusal(what, source)
    return checked(model, lambda: model.model_validate_json(raw, strict=True))


def _set_scheduler(request: Admin, runtime: Runtime | Remote) -> None:
    named = request.model_fields_set
    try:  # the request model has refused every other bad value, so only a quiet-hours window can fail here, first
        if "quietHours" in named:
            quiet = request.quietHours
            runtime.set_quiet_hours(None if quiet is None else quiet.model_dump())
        if "harness" in named:
            runtime.set_harness(request.harness)
        if "fullAccounts" in named:
            runtime.set_full_accounts(request.fullAccounts is True)
        if "sessionCap" in named:
            runtime.set_session_cap(request.sessionCap)
        if limits := {name: getattr(request, field) for field, name in _LIMIT_FIELDS.items() if field in named}:
            runtime.set_limits(limits)
    except ValueError as exc:
        raise refusal(400, {"error": str(exc)}) from exc
    if request.autopilot is not None:
        runtime.set_enabled(request.autopilot)


def _kept(store: DisplaySettings) -> tuple[Prefs, Theme, Board]:
    kept = store.read()
    return (
        Prefs(scale=kept.scale, motion=kept.motion, opensOn=kept.opens_on, density=kept.density, clock=kept.clock),
        Theme(pack=kept.theme_pack, background=kept.theme_background, imported=kept.theme_imported),
        Board(
            starmap=ViewKeep(keep=kept.starmap_keep, hours=kept.starmap_hours),
            kanban=ViewKeep(keep=kept.kanban_keep, hours=kept.kanban_hours),
        ),
    )


def opens_on(store: DisplaySettings | None) -> str:
    """The view a bare address of the page opens, as Admin keeps it."""
    return (_kept(store)[0] if store is not None else Prefs()).opensOn


def _pauses(runtime: Runtime | Remote) -> dict[str, str]:
    pauses = runtime.served_status().get("pauses") or []
    return {p["harness"]: datetime.fromtimestamp(p["until"], UTC).isoformat().replace("+00:00", "Z") for p in pauses}


def _state(runtime: Runtime | Remote, store: DisplaySettings) -> Admin:
    prefs, theme, board = _kept(store)
    return Admin.model_validate(
        {
            **runtime.settings(),
            "pauses": _pauses(runtime),
            "theme": theme.model_dump(),
            "prefs": prefs.model_dump(),
            "board": board.model_dump(),
        }
    )


def _patched[M: Prefs | Theme | ViewKeep](kept: M, patch: M | None) -> M:
    return kept if patch is None else kept.model_copy(update={k: getattr(patch, k) for k in patch.model_fields_set})


def _patched_board(kept: Board, patch: Board | None) -> Board:
    if patch is None:
        return kept
    return kept.model_copy(
        update={view: _patched(getattr(kept, view), getattr(patch, view)) for view in patch.model_fields_set}
    )


def _display(request: Admin, store: DisplaySettings) -> UiPreferences:
    prefs, theme, board = _kept(store)
    prefs, theme, board = (
        _patched(prefs, request.prefs),
        _patched(theme, request.theme),
        _patched_board(board, request.board),
    )
    return checked(
        UiPreferences,
        lambda: UiPreferences(
            scale=prefs.scale,
            motion=prefs.motion,
            opens_on=prefs.opensOn,
            density=prefs.density,
            clock=prefs.clock,
            theme_pack=theme.pack,
            theme_background=theme.background,
            theme_imported=theme.imported,
            starmap_keep=board.starmap.keep,
            starmap_hours=board.starmap.hours,
            kanban_keep=board.kanban.keep,
            kanban_hours=board.kanban.hours,
        ),
    )


def _put_admin(request: Admin, runtime: Runtime | Remote, store: DisplaySettings) -> Admin:
    named = request.model_fields_set
    if not named or "pauses" in named or any(getattr(request, field) is None for field in _VALUED if field in named):
        raise refusal(400, {"error": _ADMIN_USAGE})
    display = _display(request, store) if {"prefs", "theme", "board"} & named else None  # checked before any setter
    _set_scheduler(request, runtime)
    if display is not None:
        store.write(display)
    return _state(runtime, store)


def admin(
    source: str, method: str, raw: bytes, runtime: Runtime | Remote | None, store: DisplaySettings | None
) -> Admin:
    """Read (`GET`) every setting the Admin view governs, or set (`PUT`) any of them, naming only the fields that
    change, for a browser at `source`; raises its `Refusal`.

    A read answers any address; a write answers only the `writers` networks. A body with anything wrong changes nothing.
    """
    if runtime is None or store is None:
        raise refusal(
            404,
            {
                "error": "this instance runs no scheduler"
                if runtime is None
                else "this instance keeps no display settings"
            },
        )
    if method == "PUT":
        return _put_admin(_taken(Admin, "Admin's settings", source, raw), runtime, store)
    return _state(runtime, store)


_HARNESSES_USAGE = 'harnesses takes {"tiers": [<name>, ...]} and/or {"selected": <harness name>} and/or {"harnesses": [<harness as GET answers it>, ...]}'


def put_harnesses(
    source: str, raw: bytes, store: HarnessSettings | None, runtime: Runtime | Remote | None
) -> Harnesses:
    """Set the tiers and/or each named harness over the kept config, and the scheduler's harness for `selected`, and
    answer the whole config it keeps; raises its `Refusal`, as of a body that would leave a harness the harness rules
    refuse or the selected harness unable to start sessions, which changes nothing."""
    if store is None:
        raise refusal(404, {"error": "this instance keeps no harness config (harnesses_file)"})
    request = _taken(HarnessesRequest, "The harness config", source, raw)
    if request.tiers is None and request.selected is None and request.harnesses is None:
        raise refusal(400, {"error": _HARNESSES_USAGE})
    if request.selected is not None and runtime is None:
        raise refusal(404, {"error": "this instance runs no scheduler"})
    kept = store.current().as_toml()
    if request.tiers is not None:
        kept["tiers"] = request.tiers
    for harness in request.harnesses or ():
        body = harness.model_dump(exclude_none=True)
        kept["harnesses"][body.pop("name")] = body
    try:
        harnesses = parse_harnesses(kept)
    except HarnessError as exc:
        raise refusal(400, {"error": str(exc)}) from exc
    if runtime is not None and (request.harnesses is not None or request.selected is not None):
        chosen = request.selected or runtime.settings()["harness"]
        if not harnesses.can_start(chosen):
            raise refusal(400, {"error": f"the selected harness must be one that can start sessions, not {chosen!r}"})
    store.write(harnesses)
    if request.selected is not None and runtime is not None:
        try:  # reads the config just written, which the check above passed
            runtime.set_harness(request.selected)
        except ValueError as exc:
            raise refusal(400, {"error": str(exc)}) from exc
    return Harnesses.model_validate(harnesses.as_json())
