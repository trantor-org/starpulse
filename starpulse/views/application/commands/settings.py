"""The settings a page puts: the scheduler's admission and Admin's display, theme and Board choices."""

import logging
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ValidationError

from starpulse.board.adapters.display_settings import DisplaySettings
from starpulse.contracts.api.dto.admin import Board, Display, Theme
from starpulse.contracts.api.dto.requests import (
    AdminRequest,
    HarnessesRequest,
    SchedulerRequest,
)
from starpulse.harness_telemetry.adapters.outbound.harness_settings import HarnessSettings
from starpulse.harness_telemetry.model.harnesses import HarnessError, parse_harnesses
from starpulse.views.application.commands.guard import with_request

if TYPE_CHECKING:  # annotation only: a runtime import would put the scheduler in the Delivery worker's import closure
    from starpulse.scheduler.adapters.remote import Remote
    from starpulse.scheduler.adapters.runtime import Runtime

logger = logging.getLogger(__name__)

_ADMIN_USAGE = (
    'admin takes {"enabled": true|false}, {"harness": "<name>"} and/or '
    '{"quietHours": {"start", "end", "timezone"}|null} and/or {"sessionCap": <whole number above zero>|null} and/or '
    '{"cpuLimit": <percent above 0, at most 100>|null} and/or {"memoryLimit": <percent above 0, at most 100>|null} and/or '
    '{"display": {"scale", "motion", "view", "density", "clock"}} and/or '
    '{"board": {"starmap"|"kanban": {"keep": "midnight"|"hours"|"off", "hours": <1 to 720>}}} and/or '
    '{"theme": {"pack", "bg", "packs", "bgs"}}'
)
_LIMIT_FIELDS = {"cpuLimit": "cpu", "memoryLimit": "memory"}


def _set_scheduler(request: SchedulerRequest, runtime: Runtime | Remote) -> tuple[int, dict[str, Any]] | None:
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
    if request.enabled is not None:
        runtime.set_enabled(request.enabled)
    return None


_NAMED_VALUES = ("enabled", "display", "board", "theme")


def _kept_model[M: BaseModel](kept: dict[str, Any], model: type[M]) -> M:
    name = model.__name__.lower()
    try:
        return model.model_validate(kept.get(name, {}))
    except ValidationError as exc:
        logger.warning("admin settings: kept %s is invalid: %s", name, exc)
        return model()


def _kept(store: DisplaySettings) -> tuple[Display, Board, Theme]:
    kept = store.read()
    return _kept_model(kept, Display), _kept_model(kept, Board), _kept_model(kept, Theme)


def _state(runtime: Runtime | Remote, store: DisplaySettings) -> dict[str, Any]:
    display, board, theme = _kept(store)
    return {
        **runtime.served_status(),
        "display": display.model_dump(),
        "board": board.model_dump(),
        "theme": theme.model_dump(),
    }


@with_request(AdminRequest, "Admin's settings")
def _put_admin(request: AdminRequest, runtime: Runtime | Remote, store: DisplaySettings) -> tuple[int, dict[str, Any]]:
    named = request.model_fields_set
    if not named or any(getattr(request, field) is None for field in _NAMED_VALUES if field in named):
        return 400, {"error": _ADMIN_USAGE}
    if refusal := _set_scheduler(request, runtime):
        return refusal
    if {"display", "board", "theme"} & named:
        display, board, theme = _kept(store)
        if request.display is not None:
            display = display.model_copy(update=request.display.model_dump(exclude_none=True))
        if request.board is not None:
            board = board.model_copy(
                update={
                    view: getattr(board, view).model_copy(update=patch.model_dump(exclude_none=True))
                    for view, patch in request.board
                    if patch is not None
                }
            )
        store.write(
            {
                "display": display.model_dump(),
                "board": board.model_dump(),
                "theme": (request.theme or theme).model_dump(),
            }
        )
    return 200, _state(runtime, store)


def admin(
    source: str, method: str, raw: bytes, runtime: Runtime | Remote | None, store: DisplaySettings | None
) -> tuple[int, dict[str, Any]]:
    """Read (`GET`) the scheduler's state with the display, Board and theme every device shares, or set (`PUT`) any of the
    scheduler's settings (`scheduler`'s body), `{"display": {...}}` and/or `{"board": {...}}` with only the fields that change and/or
    `{"theme": {...}}` whole, for a browser at `source`.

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
