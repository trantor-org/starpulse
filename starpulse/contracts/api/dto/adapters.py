"""An adapter's configuration: whether it runs and its settings. A secret is held by the name of its environment
variable, never its value."""

from pydantic import JsonValue, StrictBool

from starpulse.contracts.api._base import RequestId, _Api, _Request


class AdapterDocument(_Request):
    """What `PATCH /api/v1/admin/adapters/{name}` takes. `settings` replaces the
    stored ones; a field left out stays as stored."""

    enabled: StrictBool | None = None
    settings: dict[str, JsonValue] | None = None
    requestId: RequestId = None


class AdapterConfig(_Api):
    """One adapter as stored: off with no settings for one never configured."""

    name: str
    enabled: bool
    settings: dict[str, JsonValue]


class AdapterConfigs(_Api):
    """`GET /api/v1/admin/adapters`: every adapter the server knows, by name."""

    items: list[AdapterConfig]
    total: int
