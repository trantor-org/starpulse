"""The adapters the Admin API configures: list them, read one and write one. Each answers its model and raises the
`Refusal` of what it will not do."""

from collections.abc import Callable

from starpulse.contracts.api.dto.adapters import AdapterConfig, AdapterConfigs, AdapterDocument
from starpulse.contracts.api.dto.errors import refusal
from starpulse.event_log.stream import Unavailable
from starpulse.intake.configured import Adapters, InvalidSettings, Stored, UnknownAdapter


def _held(adapters: Adapters | None, status: int = 404) -> Adapters:
    """`adapters`, else the refusal a server keeping none answers: 404 for a read and 503 for a write."""
    if adapters is None:
        raise refusal(status, {"error": "this server keeps no adapter configuration"})
    return adapters


def _known[T](adapters: Adapters, name: str, act: Callable[[], T]) -> T:
    try:
        return act()
    except UnknownAdapter:
        raise refusal(
            404, {"error": f"{name} is not an adapter here; known: {', '.join(a.name for a in adapters.listing())}"}
        ) from None
    except InvalidSettings as exc:
        raise refusal(422, {"error": str(exc)}) from exc


def _model(stored: Stored) -> AdapterConfig:
    return AdapterConfig(name=stored.name, enabled=stored.enabled, settings=stored.settings)


def adapters_list(adapters: Adapters | None) -> AdapterConfigs:
    """Every adapter the server knows, by name, off and with no settings when never configured."""
    items = [_model(stored) for stored in _held(adapters).listing()]
    return AdapterConfigs(items=items, total=len(items))


def adapter_record(name: str, adapters: Adapters | None) -> AdapterConfig:
    """The adapter `name` as stored; 404 for a name that is no adapter here."""
    held = _held(adapters)
    return _model(_known(held, name, lambda: held.get(name)))


def put_adapter(document: AdapterDocument, name: str, adapters: Adapters | None) -> AdapterConfig:
    """Enable, configure or disable the adapter `name`; 404 for a name that is no adapter here and 422, with nothing
    stored, for settings it cannot run. 503 when the row is stored but the server that runs the adapter does not
    answer: the next start runs it."""
    held = _held(adapters, 503)
    try:
        return _model(_known(held, name, lambda: held.put(name, document.enabled, document.settings)))
    except Unavailable as exc:
        raise refusal(503, {"error": f"{name} is stored as asked but not running: {exc}"}) from exc
