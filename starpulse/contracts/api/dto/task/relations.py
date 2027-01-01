"""The `relations` a create or an edit writes: the task the written one follows and the task that caused it."""

from collections.abc import Mapping, Sequence
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

__all__ = ["RELATION_FIELDS", "Relations", "TaskRelationInputV1", "expanded", "relation_fields"]

RelationKind = Literal["FOLLOWS", "CAUSED_BY"]

#: The record field the board's writer takes each relation type as.
RELATION_FIELDS: dict[RelationKind, str] = {"FOLLOWS": "follows", "CAUSED_BY": "causedBy"}


class TaskRelationInputV1(BaseModel):
    """A typed, non-blocking relation of the task being written."""

    model_config = ConfigDict(extra="forbid")

    type: RelationKind = Field(description="How the task relates to the other.")
    relatedTaskId: UUID | None = Field(
        description="The UUID of the other task; on an edit, null clears the relation of this type."
    )


def _one_per_type(relations: list[TaskRelationInputV1]) -> list[TaskRelationInputV1]:
    kinds = [each.type for each in relations]
    if repeated := sorted({kind for kind in kinds if kinds.count(kind) > 1}):
        raise ValueError(f"a task holds one relation of a type, and {', '.join(repeated)} is named twice")
    return relations


Relations = Annotated[list[TaskRelationInputV1], AfterValidator(_one_per_type)]


def relation_fields(relations: Sequence[TaskRelationInputV1]) -> dict[str, str]:
    """The record fields writing `relations` sets, each to a UUID or blank to clear it. A type it does not name is left
    as it is; an empty list clears every one."""
    if not relations:
        return dict.fromkeys(RELATION_FIELDS.values(), "")
    return {RELATION_FIELDS[each.type]: str(each.relatedTaskId or "") for each in relations}


def expanded(fields: Mapping[str, Any]) -> dict[str, Any]:
    """`fields` with its `relations`, when it names them, as the record fields they set."""
    held = dict(fields)
    if "relations" in held:
        held |= relation_fields(held.pop("relations"))
    return held
