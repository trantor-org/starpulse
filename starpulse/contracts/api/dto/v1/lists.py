"""The owner's task kinds, each with its path, as `/api/v1` answers and applies them."""

from typing import Self

from pydantic import Field, model_validator

from starpulse.contracts.api._base import RequestId, _Api, _Request
from starpulse.contracts.api.dto.v1.records import KeyedItemV1, KeyedItemWriteV1, distinct_keys
from starpulse.contracts.values.store_values import Effort

_PATH = "The phases this kind takes through the lifecycle machine, in order."


class DefaultProfileV1(_Api):
    """The model and effort a task of a kind and size draws when a session of it names none."""

    model: str = Field(description="The model tier, such as `standard` or `deep`.")
    effort: Effort = Field(description="The effort.")


class TaskKindV1(KeyedItemV1):
    path: list[str] = Field(description=_PATH)
    timeBudgets: dict[str, float] = Field(
        description="Seconds a task of this kind is meant to take in the working lane, by its size; a size the board "
        "sets none for is absent."
    )
    defaultProfiles: dict[str, DefaultProfileV1] = Field(
        {},
        description="The board's default model and effort for a task of this kind, by its size; a size with no cell is "
        "absent.",
        json_schema_extra={"readOnly": True},
    )


class TaskKindListV1(_Api):
    """The owner's task kinds: the listed ones in their order, then the dropped ones."""

    taskKinds: list[TaskKindV1] = Field(description="The kinds; empty when none was ever applied.")
    version: int = Field(description="One more after each apply.")


class TaskKindWriteV1(KeyedItemWriteV1):
    path: list[str] = Field(min_length=1, description=_PATH)


class TaskKindListWriteV1(_Request):
    """The task kinds as they are applied: whole, in their order."""

    taskKinds: list[TaskKindWriteV1] = Field(description="The whole list, in its order.")
    requestId: RequestId = None

    @model_validator(mode="after")
    def _keys(self) -> Self:
        distinct_keys(self.taskKinds)
        return self
