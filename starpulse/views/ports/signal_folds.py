"""What the analytics routes read of a task's spend, as the queries and `Services` see it."""

from collections.abc import Mapping
from typing import Any, Protocol


class SignalFoldReader(Protocol):
    """What `SignalFolds` gives the routes: one task's phase rows with its cell's recent peers' phase rows and their
    labels."""

    def task_spend(
        self, task: str, since: float
    ) -> tuple[
        dict[tuple[str, str], dict[str, Any]], dict[tuple[str, str], tuple[str, float]], Mapping[str, Mapping[str, Any]]
    ]: ...
