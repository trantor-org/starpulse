"""What the History keeps of each task, as a page or a metric reads it."""

from collections.abc import Iterable, Sequence
from datetime import datetime
from typing import Any, Protocol

from sqlalchemy import Engine

from starpulse.contracts.requests.filters import Term


class TaskPaths(Protocol):
    def lane_path(self, task: str) -> list[dict]:
        """`{at, from, to}` for each time the task changed lane, oldest first; a task never seen has none."""
        ...


class TaskStays(TaskPaths, Protocol):
    def stays(self, tasks: Iterable[str], machine: str | None = None) -> dict[str, list[dict]]:
        """Each task's Stays on `machine`, or on every machine for None, oldest first."""
        ...

    def sessions(self, tasks: Iterable[str]) -> dict[str, list[dict]]:
        """Each task's `{session, pinned_at}` for each session a claim pinned to it, oldest first."""
        ...


class TaskRecords(Protocol):
    engine: Engine

    def creation(self, task: str) -> dict | None:
        """`{at, by}` of the task's creation; None for a task with no row."""
        ...

    def completed_spend(
        self, groups: Sequence[Sequence[Term]], after: Any | None, limit: int
    ) -> tuple[list[dict], int]:
        """A page of what completed tasks spent per model and effort."""
        ...

    def finished_spend(
        self, groups: Sequence[Sequence[Term]], after: tuple[datetime, str] | None, limit: int
    ) -> tuple[list[dict], int]:
        """A page of the completed tasks' settled figures."""
        ...
