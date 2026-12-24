"""An adapter's configuration: whether it runs and its settings. A secret is held by the name of its environment
variable, never its value."""

from pydantic import JsonValue, StrictBool

from starpulse.contracts.api._base import _Api, _Request


class AdapterDocument(_Request):
    """What `PATCH /api/v1/admin/adapters/{name}` and `PUT /api/admin/adapters/{name}` take. `settings` replaces the
    stored ones; left out, they stay."""

    enabled: StrictBool
    settings: dict[str, JsonValue] | None = None


class AdapterConfig(_Api):
    """One adapter as stored: off with no settings for one never configured."""

    name: str
    enabled: bool
    settings: dict[str, JsonValue]


class AdapterConfigs(_Api):
    """`GET /api/admin/adapters`: every adapter the server knows, by name."""

    items: list[AdapterConfig]
    total: int
