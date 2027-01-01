"""What the History keeps of each task, as a page or a metric reads it."""

from collections.abc import Iterable
from typing import Protocol

from sqlalchemy import Engine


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
