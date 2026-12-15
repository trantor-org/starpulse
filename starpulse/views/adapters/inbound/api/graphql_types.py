"""Strawberry types built from the pydantic models in `contracts/api/dto/task_graph.py`, so a GraphQL field is declared once.

A resolver is attached to the model field it answers, by `Types`; every other field reads its key from the dict a resolver
returns (`default_resolver`), as graphql-core's default resolver does, so no type holds a dataclass. A `Literal` is a
`String` and so is a `StrEnum` (a harness), but the run statuses (`JobStatus`) and a dependency's kind are enums; a `dict` is `JSON`.
"""

import enum
import keyword
from collections.abc import Callable, Mapping
from datetime import datetime
from types import UnionType
from typing import Any, Literal, NewType, Union, get_args, get_origin

import strawberry
from pydantic import AwareDatetime, BaseModel
from strawberry.scalars import JSON

from starpulse.contracts.adapters import RunStatus
from starpulse.contracts.api.dto.task_graph import ID, TYPE_NAMES, Dependency
from starpulse.contracts.stamps import iso


def _serialized(value: Any) -> Any:
    """A time as ISO 8601 text with its offset: a datetime, or the epoch seconds a card of the feed holds one as."""
    return iso(value) if isinstance(value, datetime | int | float) else value


def _parsed(value: str) -> datetime:
    """The datetime of ISO 8601 text: one with no UTC offset is refused, not read as the server's local time."""
    parsed = datetime.fromisoformat(value)
    if parsed.utcoffset() is None:
        raise ValueError("a time needs its UTC offset, as in 2026-12-09T17:35:00Z")
    return parsed


_DateTime = NewType("_DateTime", datetime)
DateTime = strawberry.scalar(
    _DateTime,
    name="DateTime",
    description="A point in time as ISO 8601 text with its offset, in UTC (`2026-12-09T17:35:00.123456Z`).",
    serialize=_serialized,
    parse_value=_parsed,
)

JobStatus = strawberry.enum(
    enum.Enum("JobStatus", {status: status for status in get_args(RunStatus)}),
    name="JobStatus",
    description="A run, a step or a job's status: the engine's own state mapped onto these, kept in `raw` when it differs.",
)

DependencyKind = strawberry.enum(
    enum.Enum(
        "DependencyKind",
        {
            "TASK": strawberry.enum_value("TASK", description="Another task, or one criterion of it."),
            "INCIDENT": strawberry.enum_value(
                "INCIDENT", description="An incident's owner task, which the incident parked this one on."
            ),
            "OPERATOR": strawberry.enum_value(
                "OPERATOR",
                description="The operator's answer to a question. None is served yet: the Needs attention hold is the task's lane and `pauseReason`.",
            ),
        },
    ),
    name="DependencyKind",
    description="What a dependency waits on.",
)
_ENUMS = {get_args(RunStatus): JobStatus, get_args(Dependency.model_fields["kind"].annotation): DependencyKind}


def default_resolver(source: Any, name: str) -> Any:
    """A field's value: the key of a dict source (a keyword's trailing `_` dropped), else the attribute."""
    if isinstance(source, Mapping):
        return source.get(name.removesuffix("_"))
    return getattr(source, name)


class Types:
    """The Strawberry type of each model, built once, with the resolvers `resolvers` names for its fields."""

    def __init__(self, resolvers: Mapping[type, Mapping[str, Callable[..., Any]]]) -> None:
        self._resolvers = resolvers
        self._built: dict[type, type] = {}

    def annotation(self, tp: Any) -> Any:
        """`tp`, a model field's annotation, as the Strawberry annotation that draws it."""
        origin = get_origin(tp)
        if tp is ID:
            return strawberry.ID
        if tp is AwareDatetime:
            return DateTime
        if tp is Any or tp is dict or origin is dict:
            return JSON
        if origin is Literal:
            return _ENUMS.get(get_args(tp), str)
        if origin in (list, tuple):
            return list[self.annotation(get_args(tp)[0])]
        if origin in (Union, UnionType):
            (inner,) = (arg for arg in get_args(tp) if arg is not type(None))
            return self.annotation(inner) | None
        if isinstance(tp, type) and issubclass(tp, enum.StrEnum):
            return str
        if isinstance(tp, type) and issubclass(tp, BaseModel):
            return self(tp)
        return tp

    def __call__(self, model: type[BaseModel]) -> type:
        if model not in self._built:
            self._built[model] = self.object(
                TYPE_NAMES.get(model, model.__name__),
                {info.alias or name: (info.annotation, info.description) for name, info in model.model_fields.items()},
                self._resolvers.get(model, {}),
                (model.__doc__ or "").strip() or None,
            )
        return self._built[model]

    def object(
        self,
        name: str,
        fields: Mapping[str, tuple[Any, str | None]],
        resolvers: Mapping[str, Callable[..., Any]],
        description: str | None = None,
        *,
        subscription: bool = False,
    ) -> type:
        """The type `name` whose field `field` is `fields[field]`, its annotation (a model's raw one) and description, read
        from its resolver in `resolvers` when it has one."""
        annotations: dict[str, Any] = {}
        body: dict[str, Any] = {"__annotations__": annotations}
        for field, (raw, text) in fields.items():
            python = field + "_" if keyword.iskeyword(field) else field
            kind = self.annotation(raw)
            annotations[python] = kind
            named = {"name": field} if python != field else {}
            if (resolver := resolvers.get(field)) is None:
                body[python] = strawberry.field(description=text, **named)
            else:
                make = strawberry.subscription if subscription else strawberry.field
                body[python] = make(resolver=resolver, description=text, graphql_type=kind, **named)
        return strawberry.type(type(name, (), body), name=name, description=description)
