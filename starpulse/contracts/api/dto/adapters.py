"""An adapter's configuration: whether it runs and its settings. A secret is held by the name of its environment
variable, never its value."""

from uuid import UUID

from pydantic import Field, JsonValue, StrictBool

from starpulse.contracts.api._base import RequestId, _Api, _Request


class AdapterDocument(_Request):
    """What `PATCH /api/v1/admin/adapters/{name}` takes. `settings` replaces the
    stored ones; a field left out stays as stored."""

    id: JsonValue = Field(None, exclude=True, json_schema_extra={"readOnly": True})
    enabled: StrictBool | None = None
    settings: dict[str, JsonValue] | None = None
    requestId: RequestId = None


class AdapterConfig(_Api):
    """One adapter as stored: off with no settings for one never configured."""

    id: UUID = Field(description="The UUID of its row. Output only.", json_schema_extra={"readOnly": True})
    name: str = Field(description="The adapter's name.")
    enabled: bool = Field(description="Whether it is switched on; false for one never configured.")
    settings: dict[str, JsonValue] = Field(
        description="Its settings by name, a secret as the name of the environment variable that holds it; empty for one "
        "never configured."
    )


class AdapterConfigs(_Api):
    """`GET /api/v1/admin/adapters`: every adapter the server knows, by name."""

    items: list[AdapterConfig]
    total: int
