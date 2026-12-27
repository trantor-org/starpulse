"""What a board tool takes and how a call with arguments it cannot take is refused: the constrained text, the arguments of
the exit tools, and `InvalidArguments`, the refusal that carries Pydantic's own faults."""

import re
from typing import Annotated, Any, Literal, NotRequired, TypedDict

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, ValidationInfo, computed_field
from pydantic.json_schema import GenerateJsonSchema, JsonSchemaValue
from pydantic_core import PydanticCustomError, core_schema

from starpulse.contracts.requests.refusals import FieldFault

__all__ = [
    "OLD_LIST",
    "Checkpoint",
    "FieldFault",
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


class Checkpoint(TypedDict):
    """Where a parked task's work stands and what to do next, which a fresh session reads first."""

    __pydantic_config__ = ConfigDict(extra="forbid")  # type: ignore[misc]  # ty: ignore[invalid-typed-dict-statement]
    state: Text
    next: Text
    at: NotRequired[float]  # when the board stored it; a writer's own value is replaced


def note_text(note: Checkpoint) -> str:
    """The comment a park's note is left as."""
    return f"Where the work stands: {note['state'].strip()}\n\nNext step: {note['next'].strip()}"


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


_DEPLOY_APPLIED = re.compile(r"starpulse\.[^.\s]+\.deploy\.[^.\s]+\.applied")


def _beside_a_deploy(commit: str | None, info: ValidationInfo) -> str | None:
    until = info.data.get("until")
    if commit is not None and until is not None and not _DEPLOY_APPLIED.fullmatch(until.strip()):
        raise ValueError(
            "only a deploy subject (`starpulse.<board>.deploy.<component>.applied`) as `until` reports which build "
            "is live, so no other wait can be met by a commit"
        )
    return commit


class ParkArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: Text = Field(description="what is outstanding, recorded with the move")
    until: Text = Field(
        description="TASK-<n> (or TASK-<n>#<criterion>) to wait for, else an alert, deploy, job or pull request (`pr.<n>.merged`) event subject whose "
        "first arrival releases the task (a YAML list of `{id, kind: event, subject}` names several); to ask the "
        "operator instead, use board_ask"
    )
    checkpoint: Checkpoint = Field(
        description="where the work stands (`state`) and the next step (`next`), left as a comment on the task: the "
        "session that resumes it may start fresh and reads this first"
    )
    commit: Annotated[Text | None, AfterValidator(_beside_a_deploy)] = Field(
        None,
        description="beside a deploy `until`, the SHA, or TASK-<n> for its merge commit, that must be live: only a build "
        "holding it releases the task",
    )


class NoArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")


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
