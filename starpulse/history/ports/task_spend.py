"""The Stays a task's spend is read from."""

from collections.abc import Iterable
from typing import Any, Protocol

from sqlalchemy import Engine


class SpentStays(Protocol):
    def of_tasks(
        self, engine: Engine, tasks: Iterable[str], machine: str | None = None, live: bool = False
    ) -> dict[str, list[dict[str, Any]]]:
        """Each task's Stays with the spend each holds, oldest first; `live` adds the open ones."""
        ...

    def overcounted(self, engine: Engine, tasks: Iterable[str], before: float) -> set[str]:
        """Those of `tasks` whose spend from before `before` may count a call more than once."""
        ...
