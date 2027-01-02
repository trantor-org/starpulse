# Each class narrows `code` to its own literal, which OpenAPI tells a status's causes apart by.
# ty: ignore[incompatible-attribute-override, incompatible-mutable-override]
"""The refusal of a body its model refuses, for every tier: the HTTP routes answer it, and a writer outside HTTP
carries it to its caller. `contracts.api.dto.errors` holds the refusals only a route answers."""

from typing import Any, ClassVar, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator
from pydantic.json_schema import SkipJsonSchema
from pydantic_core import to_jsonable_python


class Sent(BaseModel):
    """A body the server sends: unknown fields are ignored, so a field the server adds never breaks a client pinned
    to an older StarPulse."""

    model_config = ConfigDict(extra="ignore", populate_by_name=True)


def _always_sent(schema: dict[str, Any]) -> None:
    schema["required"] = sorted({*schema.get("required", []), "code", "error"})


#: The type of the fault of a field the validation profile refuses, its `msg` saying everything the profile refuses of it.
PROFILE_FAULT = "validation_profile"


class ApiError(Sent):
    """Every refusal: its cause's `code` and what went wrong. A 422 for a body its request model refuses also names that
    `model` and the JSON `schema` a valid value of the refused field meets."""

    model_config = ConfigDict(json_schema_extra=_always_sent)
    status: ClassVar[int]

    code: str = "refused"
    error: str = ""
    model: str | None = None
    field_schema: dict[str, Any] | None = Field(None, alias="schema")
    #: The position in a batch's `requests` of the item refused; only a batch's refusal carries it.
    request: SkipJsonSchema[int | None] = None

    @model_validator(mode="after")
    def _sent(self) -> Self:
        # assigned even when unchanged: the routes dump with `exclude_unset`, so an assignment is what sends them
        self.code, self.error = self.code, self.error if "error" in self.model_fields_set else self._message()
        return self

    def _message(self) -> str:
        raise ValueError("a refusal with no cause states its `error`")

    def refused(self, close: bool = False) -> Refusal:
        """This refusal, to raise; `close` closes the connection after it."""
        return Refusal(self.status, self, close)


class FieldFault(Sent):
    """One fault of a body as Pydantic reports it: where it is, what is wrong, the kind of fault and its context."""

    loc: list[str | int]
    msg: str
    type: str
    ctx: dict[str, Any] | None = None

    @field_validator("ctx", mode="before")
    @classmethod
    def _as_json(cls, ctx: object) -> object:
        return to_jsonable_python(ctx, fallback=str)  # a validator's own exception sits in `ctx`, as its text

    @classmethod
    def listed(cls, error: ValidationError, *under: str) -> list[Self]:
        """Every fault of `error`, each located under the path `under` the value it refused."""
        return [cls.model_validate(fault | {"loc": [*under, *fault["loc"]]}) for fault in error.errors()]


class Unprocessable(ApiError):
    """A 422: a body its request model, or the store, refuses. A fault of the body's shape lists each `detail`."""

    status: ClassVar[int] = 422
    code: Literal["unprocessable"] = "unprocessable"
    detail: list[FieldFault] | None = None


class InvalidBody(Unprocessable):
    """A 422: a body its request model refuses, worded by its first fault and each of the validation profile."""

    code: Literal["invalid_body"] = "invalid_body"
    detail: list[FieldFault] = Field(min_length=1)
    model: str

    def _message(self) -> str:
        return self._worded(self.detail[0])

    def _worded(self, first: FieldFault) -> str:
        """`first`, then every other fault of the validation profile, so one beside another still says what to fix."""
        faults = [first, *(fault for fault in self.detail if fault.type == PROFILE_FAULT and fault is not first)]
        worded = []
        for fault in faults:
            where = ".".join(str(part) for part in fault.loc)
            worded.append(f"{where + ': ' if where else ''}{fault.msg}")
        return f"invalid request: {'; '.join(worded)}"

    @classmethod
    def of(cls, error: ValidationError, *under: str, **fields: Any) -> Self:
        """The body for what `error` refused, naming its model and every fault."""
        return cls(detail=FieldFault.listed(error, *under), model=error.title, **fields)


class Refusal(Exception):
    """A write refused: the `model` its body is answered with under `status`, any `headers` its status calls for, and
    whether the connection closes."""

    def __init__(self, status: int, model: ApiError, close: bool = False) -> None:
        super().__init__(status)
        self.status, self.model, self.close = status, model, close
        self.headers: dict[str, str] = {}
