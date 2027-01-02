"""The parts of a task's key, as a reply sends them beside the key: a client renders
`<keyLabel>-<keyZeros><keyNumber><keySuffix>`."""

from pydantic import Field
from pydantic.config import JsonDict

from starpulse.contracts.api._base import _Api

_SET: JsonDict = {"readOnly": True}
_LABEL = "The label of its key, `PROJ` in `PROJ-45`. Output only."
_ZEROS = "The zeros its key writes before the number, `00` in `PROJ-007`; empty for none. Output only."
_NUMBER = "The number of its key, `45` in `PROJ-45`. Output only."
_SUFFIX = "What follows the number of a subtask's key, `.1` in `PROJ-45.1`; empty for none. Output only."
_NO_TASK = " Null where no task is named."


class KeyPartsV1(_Api):
    """What a reply about a task says of its key."""

    keyLabel: str = Field(..., description=_LABEL, json_schema_extra=_SET)
    keyZeros: str = Field(..., description=_ZEROS, json_schema_extra=_SET)
    keyNumber: int = Field(..., description=_NUMBER, json_schema_extra=_SET)
    keySuffix: str = Field(..., description=_SUFFIX, json_schema_extra=_SET)


class OptionalKeyPartsV1(_Api):
    """What a record of a task, or of a run no task holds, says of the task's key."""

    keyLabel: str | None = Field(..., description=_LABEL + _NO_TASK, json_schema_extra=_SET)
    keyZeros: str | None = Field(..., description=_ZEROS + _NO_TASK, json_schema_extra=_SET)
    keyNumber: int | None = Field(..., description=_NUMBER + _NO_TASK, json_schema_extra=_SET)
    keySuffix: str | None = Field(..., description=_SUFFIX + _NO_TASK, json_schema_extra=_SET)
