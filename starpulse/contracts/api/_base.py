"""The base models of the API: a body the server sends, and a body the server takes."""

import json
from dataclasses import dataclass
from functools import cache
from typing import Annotated, Any, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    GetCoreSchemaHandler,
    ValidationError,
    ValidationInfo,
)
from pydantic_core import PydanticCustomError, core_schema, from_json, to_json

from starpulse.contracts.requests.refusals import PROFILE_FAULT
from starpulse.contracts.requests.refusals import Sent as _Api
from starpulse.contracts.values.spelling import respelled

#: The most characters a `requestId` holds, in a body or a query.
REQUEST_ID_MAX = 128
REQUEST_ID_MEANING = "The client's key for this send: a write sent again with it answers the first send's answer."
#: A `requestId` in a body that is a request of its own: the client's key for one send of a write, in no dump.
RequestId = Annotated[
    str | None,
    Field(exclude=True, min_length=1, max_length=REQUEST_ID_MAX, description=REQUEST_ID_MEANING),
]


def board_value(field: str) -> AfterValidator:
    """Spells a `status`, `type` or `kind` as the board defines it, through the `spell` of the validation context."""

    def spell(value: str, info: ValidationInfo) -> str:
        board = (info.context or {}).get("spell")
        return value if board is None else board(field, value)

    return AfterValidator(spell)


@dataclass(frozen=True)
class CustomField:
    """Marks a request field the owner's validation profile checks, `field` its name there.

    A validation context with a `profile` judge, `(task, field, value)` to its violations, refuses the value as one
    fault wording and holding them all. `task` is the context's, the task an edit writes, None for a create."""

    field: str

    def __get_pydantic_core_schema__(self, source: Any, handler: GetCoreSchemaHandler) -> core_schema.CoreSchema:
        return core_schema.with_info_after_validator_function(self._judged, handler(source))

    def _judged(self, value: str, info: core_schema.ValidationInfo) -> str:
        context = info.context or {}
        judge = context.get("profile")
        if judge is not None and (violations := judge(context.get("task"), self.field, value)):
            why = "; ".join(each["message"] for each in violations)
            # `why` is substituted last: a brace in a rule's own message is never read as a key of the context
            raise PydanticCustomError(PROFILE_FAULT, "{why}", {"violations": violations, "why": why})
        return value


def _same(model: type[BaseModel], name: str, **settings: Any) -> Any:
    """A field of these `settings` described as `model` describes its field `name`."""
    return Field(**settings, description=model.model_fields[name].description)


class _Request(_Api):
    """A body the server takes: unknown fields are an error, so a misspelt field is refused instead of dropped. A value
    of a fixed set is taken in any spelling and held as the set declares it."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    @classmethod
    def model_validate(cls, obj: Any, **how: Any) -> Self:
        # a body spelled as declared is read as it is: the walk for other spellings costs more than the read
        try:
            return super().model_validate(obj, **how)
        except ValidationError:
            if (schema := _fixed(cls)) is None:
                raise
        return super().model_validate(respelled(schema, obj), **how)

    @classmethod
    def model_validate_json(cls, json_data: str | bytes | bytearray, **how: Any) -> Self:
        try:
            return super().model_validate_json(json_data, **how)
        except ValidationError:
            if (schema := _fixed(cls)) is None:
                raise
            try:
                sent = from_json(json_data)
            except ValueError:
                sent = None
            if sent is None or (read := respelled(schema, sent)) == sent:
                raise
        # respelled as JSON, so a strict read of the body stays a read of JSON
        return super().model_validate_json(to_json(read), **how)


@cache
def _fixed(model: type[_Request]) -> dict[str, Any] | None:
    """`model`'s JSON schema, None when it holds no fixed set."""
    schema = model.model_json_schema()
    text = json.dumps(schema)
    return schema if '"enum"' in text or '"const"' in text else None
