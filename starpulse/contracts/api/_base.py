"""The base models of the API: a body the server sends, and a body the server takes."""

import json
from functools import cache
from typing import Annotated, Any, Self

from pydantic import AfterValidator, AliasChoices, BaseModel, ConfigDict, Field, ValidationError, ValidationInfo
from pydantic_core import from_json, to_json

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


def _same(model: type[BaseModel], name: str, **settings: Any) -> Any:
    """A field of these `settings` described as `model` describes its field `name`."""
    return Field(**settings, description=model.model_fields[name].description)


def _old_items(name: str) -> Any:
    """The `items` a list still answers beside its records' own `name`, deprecated and optional."""
    return Field(default_factory=list, deprecated=True, description=f"The same records as `{name}`, which replaces it.")


def _or_items(name: str) -> Any:
    """The `name` a list is applied under, which a body may still call `items`; one naming both is refused."""
    return Field(validation_alias=AliasChoices(name, "items"), description="The whole list, in its order.")


def _takes_items(name: str) -> ConfigDict:
    """The settings of a write whose `name` is `_or_items`: its schema shows both names, the old one deprecated."""

    def described(schema: dict[str, Any]) -> None:
        fields = schema["properties"]
        old = {"deprecated": True, "description": f"The old name of `{name}`: a body names one of the two."}
        fields["items"] = fields[name] | {"title": "Items"} | old
        schema["required"] = [each for each in schema["required"] if each != name]
        schema["oneOf"] = [{"required": [name]}, {"required": ["items"]}]

    return ConfigDict(json_schema_extra=described)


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
