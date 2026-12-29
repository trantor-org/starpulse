"""The owner's task kinds, each with its path, as `/api/v1` answers and applies them."""

from typing import Self

from pydantic import Field, model_validator

from starpulse.contracts.api._base import RequestId, _Api, _old_items, _or_items, _Request, _takes_items
from starpulse.contracts.api.dto.v1.records import KeyedItemV1, KeyedItemWriteV1, distinct_keys

_PATH = "The phases this kind takes through the lifecycle machine, in order."


class TaskKindV1(KeyedItemV1):
    path: list[str] = Field(description=_PATH)
    timeBudgets: dict[str, float] = Field(
        description="Seconds a task of this kind is meant to take in the working lane, by its size; a size the board "
        "sets none for is absent."
    )


class TaskKindListV1(_Api):
    """The owner's task kinds: the listed ones in their order, then the dropped ones."""

    taskKinds: list[TaskKindV1] = Field(description="The kinds; empty when none was ever applied.")
    items: list[TaskKindV1] = _old_items("taskKinds")
    version: int = Field(description="One more after each apply.")


class TaskKindWriteV1(KeyedItemWriteV1):
    path: list[str] = Field(min_length=1, description=_PATH)


class TaskKindListWriteV1(_Request):
    """The task kinds as they are applied: whole, in their order."""

    model_config = _takes_items("taskKinds")
    taskKinds: list[TaskKindWriteV1] = _or_items("taskKinds")
    requestId: RequestId = None

    @model_validator(mode="after")
    def _keys(self) -> Self:
        distinct_keys(self.taskKinds)
        return self
