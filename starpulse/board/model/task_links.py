"""A task's stored link and the refusal of one: a pull request delivers one task."""

from dataclasses import dataclass


@dataclass(frozen=True)
class StoredLink:
    task: str
    role: str
    ref: str
    requested_by: str
    at: float


class DeliveredElsewhere(Exception):
    """The pull request already delivers another task, named by its UUID."""

    def __init__(self, task: str) -> None:
        super().__init__(task)
        self.task = task
