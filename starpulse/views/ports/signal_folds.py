"""What the analytics routes read of a task's spend, as the queries and `Services` see it."""

from collections.abc import Collection, Mapping
from typing import Any, Protocol

#: Each peer's (task, phase) weighed as its (profile, wte).
type Weighed = dict[tuple[str, str], tuple[str, float]]
#: A task's phase rows, its cell's recent peers' weighed phase rows, and the board's labels of them and it.
type Spend = tuple[dict[tuple[str, str], dict[str, Any]], Weighed, Mapping[str, Mapping[str, Any]]]


class SignalFoldReader(Protocol):
    """What `SignalFolds` gives the routes: each task's phase rows with its cell's recent peers' phase rows and their
    labels, for many tasks in one read."""

    def tasks_spend(self, tasks: Collection[str], since: float) -> dict[str, Spend]: ...
