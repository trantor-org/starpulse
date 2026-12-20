"""Encoding of the API's bodies: each one validated through its model before it is sent."""

from typing import Any

from pydantic import BaseModel, TypeAdapter

from starpulse.contracts.api.declared import BODIES

_ADAPTERS: dict[int, TypeAdapter[Any]] = {}


def encode(kind: str, data: Any) -> bytes:
    """The JSON bytes of `data` as the route `kind` may send it, raising `ValidationError` for a body no model of
    `BODIES[kind]` accepts; the page reads only fields a model names."""
    adapter = _adapter(BODIES[kind])  # built once: building one costs more than a small body
    body = adapter.validate_python(data)
    # a model dumps through its own serializer: the union's tries each member in turn, 4x slower on a 200 KB body
    if isinstance(body, BaseModel):
        return body.__pydantic_serializer__.to_json(body, by_alias=True, exclude_unset=True)
    return adapter.dump_json(body, by_alias=True, exclude_unset=True)


def _adapter(annotation: Any) -> TypeAdapter[Any]:
    if (adapter := _ADAPTERS.get(id(annotation))) is None:
        adapter = _ADAPTERS[id(annotation)] = TypeAdapter(annotation)
    return adapter
