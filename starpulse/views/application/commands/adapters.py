"""The adapters the Admin API configures: list them, read one and write one. Each answers its model and raises the
`Refusal` of what it will not do."""

from collections.abc import Callable

from starpulse.contracts.api.dto.adapters import AdapterConfig, AdapterConfigs, AdapterDocument
from starpulse.contracts.api.dto.errors import (
    ApiError,
    InvalidAdapterSettings,
    NoAdapterConfig,
    NoAdapterStore,
    NotHere,
)
from starpulse.intake.declaration.configured import Adapters, InvalidSettings, Stored, UnknownAdapter


def _held(adapters: Adapters | None, refused: type[ApiError] = NoAdapterConfig) -> Adapters:
    """`adapters`, else the refusal a server keeping none answers: 404 for a read and 503 for a write."""
    if adapters is None:
        raise refused().refused()
    return adapters


def _known[T](adapters: Adapters, name: str, act: Callable[[], T]) -> T:
    try:
        return act()
    except UnknownAdapter:
        raise NotHere(noun="adapter", ref=name, known=[a.name for a in adapters.listing()]).refused() from None
    except InvalidSettings as exc:
        raise InvalidAdapterSettings(error=str(exc)).refused() from exc


def _model(stored: Stored) -> AdapterConfig:
    return AdapterConfig.model_validate(stored._asdict())  # refused with no `id`: a server keeps every row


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
    stored, for settings it cannot run. The next reload applies the row."""
    held = _held(adapters, NoAdapterStore)
    return _model(_known(held, name, lambda: held.put(name, document.enabled, document.settings)))
