"""The read routes of the machines."""

from pydantic import Field

from starpulse.contracts.api._base import _Api
from starpulse.contracts.api.dto.machine_definition import (
    MACHINE_ARCHIVE_REASON,
    MACHINE_PARENTS,
    MACHINE_TYPE,
    MachineLink,
    MachineType,
)


class MachineRow(_Api):
    """A machine of `GET /api/v1/machines`: its name, its declared `type` and the links of the machines it runs under."""

    id: str | None = Field(
        None,
        description="The UUID of the machine's row; null for one the store holds no row of. Output only.",
        json_schema_extra={"readOnly": True, "format": "uuid"},
    )
    name: str = Field(description="The machine's name.")
    type: MachineType = Field(description=MACHINE_TYPE)
    parents: list[MachineLink] = Field([], description=MACHINE_PARENTS)
    etag: str | None = Field(
        None,
        description="Covers the fields a caller can edit; null where the reply carries none.",
        json_schema_extra={"readOnly": True},
    )
    archiveReason: str | None = Field(None, description=MACHINE_ARCHIVE_REASON, json_schema_extra={"readOnly": True})
