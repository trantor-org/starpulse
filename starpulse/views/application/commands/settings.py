"""The settings a page puts: Admin's settings and the harness config."""

import logging
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from starpulse.board.adapters.display_settings import DisplaySettings
from starpulse.contracts.api.dto.admin import Admin, Board, Prefs, Theme, ViewKeep
from starpulse.contracts.api.dto.requests import HarnessesRequest
from starpulse.harness_telemetry.adapters.outbound.harness_settings import HarnessSettings
from starpulse.harness_telemetry.model.harnesses import HarnessError, parse_harnesses
from starpulse.views.application.commands.guard import with_request

if TYPE_CHECKING:  # annotation only: a runtime import would put the scheduler in the Delivery worker's import closure
    from starpulse.scheduler.adapters.remote import Remote
    from starpulse.scheduler.adapters.runtime import Runtime

logger = logging.getLogger(__name__)


_ADMIN_USAGE = (
    'admin takes any of {"autopilot": true|false, "harness": "<name>", "quietHours": {"start", "end", "timezone"}|null, '
    '"sessionCap": <whole number above zero>|null, "cpuLimit": <percent above 0, at most 100>|null, '
    '"memoryLimit": <percent above 0, at most 100>|null, "theme": {"pack", "background", "imported"}, '
    '"prefs": {"scale", "motion", "opensOn", "density", "clock"}, '
    '"board": {"starmap"|"kanban": {"keep": "midnight"|"hours"|"off", "hours": <1 to 720>}}}; pauses are the scheduler\'s to set'
)
_LIMIT_FIELDS = {"cpuLimit": "cpu", "memoryLimit": "memory"}
#: The fields a write may name but never null: each holds a value, and none clears it.
_VALUED = ("autopilot", "harness", "theme", "prefs", "board")


def _set_scheduler(request: Admin, runtime: Runtime | Remote) -> tuple[int, dict[str, Any]] | None:
    named = request.model_fields_set
    try:  # the request model has refused every other bad value, so only a quiet-hours window can fail here, first
        if "quietHours" in named:
            quiet = request.quietHours
            runtime.set_quiet_hours(None if quiet is None else quiet.model_dump())
        if "harness" in named:
            runtime.set_harness(request.harness)
        if "sessionCap" in named:
            runtime.set_session_cap(request.sessionCap)
        if limits := {name: getattr(request, field) for field, name in _LIMIT_FIELDS.items() if field in named}:
            runtime.set_limits(limits)
    except ValueError as exc:
        return 400, {"error": str(exc)}
    if request.autopilot is not None:
        runtime.set_enabled(request.autopilot)
    return None


def _kept(store: DisplaySettings) -> tuple[Prefs, Theme, Board]:
    kept = store.read()

    def one[M: Prefs | Theme | Board](model: type[M], key: str) -> M:
        try:
            return model.model_validate(kept.get(key, {}))
        except ValidationError as exc:  # fail closed: a value the models refuse is no choice made
            logger.warning("admin settings: kept %s is invalid: %s", key, exc)
            return model()

    return one(Prefs, "prefs"), one(Theme, "theme"), one(Board, "board")


def _pauses(runtime: Runtime | Remote) -> dict[str, str]:
    pauses = runtime.served_status().get("pauses") or []
    return {p["harness"]: datetime.fromtimestamp(p["until"], UTC).isoformat().replace("+00:00", "Z") for p in pauses}


def _state(runtime: Runtime | Remote, store: DisplaySettings) -> dict[str, Any]:
    prefs, theme, board = _kept(store)
    return {
        **runtime.settings(),
        "pauses": _pauses(runtime),
        "theme": theme.model_dump(),
        "prefs": prefs.model_dump(),
        "board": board.model_dump(),
    }


def _patched[M: Prefs | Theme | ViewKeep](kept: M, patch: M | None) -> M:
    return kept if patch is None else kept.model_copy(update={k: getattr(patch, k) for k in patch.model_fields_set})


def _patched_board(kept: Board, patch: Board | None) -> Board:
    if patch is None:
        return kept
    return kept.model_copy(update={view: _patched(getattr(kept, view), getattr(patch, view)) for view in patch.model_fields_set})


@with_request(Admin, "Admin's settings")
def _put_admin(request: Admin, runtime: Runtime | Remote, store: DisplaySettings) -> tuple[int, dict[str, Any]]:
    named = request.model_fields_set
    if not named or "pauses" in named or any(getattr(request, field) is None for field in _VALUED if field in named):
        return 400, {"error": _ADMIN_USAGE}
    if refusal := _set_scheduler(request, runtime):
        return refusal
    if {"prefs", "theme", "board"} & named:
        prefs, theme, board = _kept(store)
        store.write(
            {
                "prefs": _patched(prefs, request.prefs).model_dump(),
                "theme": _patched(theme, request.theme).model_dump(),
                "board": _patched_board(board, request.board).model_dump(),
            }
        )
    return 200, _state(runtime, store)


def admin(
    source: str, method: str, raw: bytes, runtime: Runtime | Remote | None, store: DisplaySettings | None
) -> tuple[int, dict[str, Any]]:
    """Read (`GET`) every setting the Admin view governs, or set (`PUT`) any of them, naming only the fields that
    change, for a browser at `source`.

    A read answers any address; a write answers only the `writers` networks. A body with anything wrong changes nothing.
    """
    if runtime is None or store is None:
        return 404, {"error": "this instance runs no scheduler" if runtime is None else "this instance keeps no display settings"}
    if method == "PUT":
        return _put_admin(source, raw, runtime, store)
    return 200, _state(runtime, store)


_HARNESSES_USAGE = 'harnesses takes {"tiers": [<name>, ...]} and/or {"harnesses": [<harness as GET answers it>, ...]}'


@with_request(HarnessesRequest, "The harness config")
def put_harnesses(request: HarnessesRequest, store: HarnessSettings) -> tuple[int, dict[str, Any]]:
    """Set the tiers and/or each named harness over the kept config: the HTTP status and the whole config it keeps,
    or the refusal of a body that would leave a harness the harness rules refuse, which changes nothing."""
    if request.tiers is None and request.harnesses is None:
        return 400, {"error": _HARNESSES_USAGE}
    kept = store.current().as_toml()
    if request.tiers is not None:
        kept["tiers"] = request.tiers
    for harness in request.harnesses or ():
        body = harness.model_dump(exclude_none=True)
        kept["harnesses"][body.pop("name")] = body
    try:
        harnesses = parse_harnesses(kept)
    except HarnessError as exc:
        return 400, {"error": str(exc)}
    store.write(harnesses)
    return 200, harnesses.as_json()
