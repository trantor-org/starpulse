"""What a board tool takes and how a call with arguments it cannot take is refused: the constrained text, the arguments of
the exit tools and of `board_query`, and `InvalidArguments`, the refusal that carries Pydantic's own faults."""

from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, JsonValue, computed_field, field_validator
from pydantic.json_schema import GenerateJsonSchema, JsonSchemaValue
from pydantic_core import PydanticCustomError, core_schema, to_jsonable_python

__all__ = [
    "OLD_LIST",
    "FieldFault",
    "GraphqlRequest",
    "InvalidArguments",
    "NoArguments",
    "ParkArguments",
    "Text",
    "schema_of",
]

#: Ends the refusal of a session on no task: the bridge restarts only a task's holder on a tool change, so this one may
#: call with a list from before a release.
OLD_LIST = (
    "This session may hold a tool list from before a StarPulse release: call again with what is served now, or "
    "reconnect the `starpulse` server with `/mcp` to list the new set."
)


def _held(text: str) -> str:
    if not text.strip():
        raise PydanticCustomError("blank", "must not be blank")
    return text


#: Text that holds something, kept as the caller wrote it.
Text = Annotated[str, AfterValidator(_held)]


class FieldFault(BaseModel):
    """One fault of a body as Pydantic reports it: where it is, what is wrong, the kind of fault and its context."""

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    loc: list[str | int]
    msg: str
    type: str
    ctx: dict[str, Any] | None = None

    @field_validator("ctx", mode="before")
    @classmethod
    def _as_json(cls, ctx: object) -> object:
        return to_jsonable_python(ctx, fallback=str)  # a validator's own exception sits in `ctx`, as its text


class InvalidArguments(BaseModel):
    """A board tool call refused for its arguments. A caller that may hold an old tool list is also told the arguments
    `takes` that `where`, the refusing object, takes now."""

    code: Literal["invalid_arguments"] = "invalid_arguments"
    tool: str
    detail: list[FieldFault] = Field(min_length=1)
    where: str | None = None
    takes: list[str] | None = None

    @computed_field
    @property
    def error(self) -> str:
        faults = "; ".join(
            f"{'.'.join(map(str, fault.loc))}: {fault.msg}" if fault.loc else fault.msg for fault in self.detail
        )
        if self.takes is None:
            return f"{self.tool}: {faults}"
        return f"{self.tool}: {faults}. {OLD_LIST} {self.where} takes: {', '.join(self.takes) or 'no argument'}."


class ParkArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: Text = Field(description="what is outstanding, recorded with the move")
    until: Text = Field(
        description="TASK-<n> (or TASK-<n>#<criterion>) to wait for, else an alert, deploy or job event subject whose "
        "first arrival releases the task; to ask the operator instead, use board_ask"
    )


class NoArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")


class GraphqlRequest(BaseModel):
    """`POST /graphql`: one GraphQL document and the operation of it to run."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    query: str = Field(description="The GraphQL document: a fragment and the named queries a view stores.")
    operationName: str | None = Field(None, description="The operation of the document to run.")
    variables: dict[str, JsonValue] | None = Field(None, description="The values of the operation's variables.")


class _InputSchema(GenerateJsonSchema):
    """A tool's input schema as an agent reads it: no titles, and no `null` default of an argument left out."""

    def field_title_should_be_set(self, schema: Any) -> bool:
        return False

    def default_schema(self, schema: core_schema.WithDefaultSchema) -> JsonSchemaValue:
        made = super().default_schema(schema)
        if made.get("default", 0) is None:
            del made["default"]
        return made


def schema_of(model: type[BaseModel]) -> dict[str, Any]:
    """The input schema of a tool whose arguments `model` validates."""
    schema = model.model_json_schema(schema_generator=_InputSchema)
    schema.pop("title", None)
    return schema
