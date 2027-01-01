"""A task's source: the deduplication key of the program that filed it.

The API carries it as `{producer, key}`. A task record stores it as the one string `producer:key`, which names the same
pair because a producer holds no colon.
"""

import re
from typing import Annotated

from pydantic import AfterValidator, BaseModel, BeforeValidator, ConfigDict, Field, PlainSerializer

PRODUCER_PATTERN = r"^[a-z][a-z0-9-]*$"
KEY_PATTERN = r"^[a-z0-9][a-z0-9._-]*$"


class TaskSource(BaseModel):
    """The key a program files a task under, so that it files the task once. Where a task came from goes in its
    description.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    producer: str = Field(
        pattern=PRODUCER_PATTERN, description="The name of the program that files the task, in lower-case kebab case."
    )
    key: str = Field(pattern=KEY_PATTERN, description="That program's own stable identifier of what the task is for.")

    def __str__(self) -> str:
        return f"{self.producer}:{self.key}"

    @classmethod
    def read(cls, stored: object) -> object:
        """The source a record stores as `stored`, None for none. Anything but text is returned as it is."""
        if not isinstance(stored, str):
            return stored
        if not stored:
            return None
        producer, _, key = stored.partition(":")
        return cls(producer=producer, key=key)


def check_stored(stored: str) -> None:
    """Raise ValueError unless `stored` is empty or the `producer:key` text of a source: what a writer in this process
    must hand a record.
    """
    producer, _, key = stored.partition(":")
    if stored and not (re.fullmatch(PRODUCER_PATTERN, producer) and re.fullmatch(KEY_PATTERN, key)):
        raise ValueError(
            f"source must read `producer:key`, the producer {PRODUCER_PATTERN} and the key {KEY_PATTERN}, not {stored!r}"
        )


def _stored(source: TaskSource | None) -> str:
    return str(source) if source else ""


#: A source a write names. Validated, it holds the text the record stores, and null clears it; serialized, it is the
#: object again.
SourceWrite = Annotated[
    TaskSource | None,
    AfterValidator(_stored),
    PlainSerializer(TaskSource.read, return_type=TaskSource | None),
]
#: A source a read answers, from the text the record stores.
SourceRead = Annotated[TaskSource | None, BeforeValidator(TaskSource.read)]
