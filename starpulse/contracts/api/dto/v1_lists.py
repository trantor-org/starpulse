"""The owner's task kinds, each with its path, as `/api/v1` answers and applies them."""

from typing import Self

from pydantic import Field, model_validator

from starpulse.contracts.api._base import RequestId, _Api, _Request
from starpulse.contracts.api.dto.v1_records import KeyedItemV1, KeyedItemWriteV1
from starpulse.contracts.values.spelling import clash

_PATH = "The phases this kind takes through the lifecycle machine, in order."


class TaskKindV1(KeyedItemV1):
    path: list[str] = Field(description=_PATH)
    timeBudgets: dict[str, float] = Field(
        description="Seconds a task of this kind is meant to take in the working lane, by its size; a size the board "
        "sets none for is absent."
    )


class TaskKindListV1(_Api):
    """The owner's task kinds: the listed ones in their order, then the dropped ones."""

    items: list[TaskKindV1] = Field(description="The kinds; empty when none was ever applied.")
    version: int = Field(description="One more after each apply.")


class TaskKindWriteV1(KeyedItemWriteV1):
    path: list[str] = Field(min_length=1, description=_PATH)


class TaskKindListWriteV1(_Request):
    """The task kinds as they are applied: whole, in their order."""

    items: list[TaskKindWriteV1]
    requestId: RequestId = None

    @model_validator(mode="after")
    def _keys(self) -> Self:
        keys = [item.key for item in self.items]
        if len(set(keys)) != len(keys):
            raise ValueError("a list names a key once")
        if pair := clash(keys):
            raise ValueError(f"{pair[0]} and {pair[1]} read as one name: keep one")
        return self
