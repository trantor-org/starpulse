"""What the analytics routes read of a task's spend, as the queries and `Services` see it."""

from collections.abc import Collection, Mapping, Sequence
from datetime import datetime
from typing import Any, Protocol

from starpulse.contracts.requests.filters import Term
from starpulse.history.model.spend import Norms

#: A task's phase rows, its cell's medians where its norm is read, and the board's labels of it.
type Spend = tuple[
    dict[tuple[str, str], dict[str, Any]], Mapping[tuple[str, int], Norms], Mapping[str, Mapping[str, Any]]
]


class SignalFoldReader(Protocol):
    """What `SignalFolds` gives the routes: one task's spend reply as the database assembles it, and each task's phase
    rows with its cell's stored medians and its labels, for many tasks in one read."""

    def spend_reply(self, task: str, since: float, named: Mapping[str, Any]) -> str: ...

    def spend_records(
        self,
        groups: Sequence[Sequence[Term]],
        after: tuple[datetime, str] | None,
        limit: int,
        now: float,
        *,
        phases: bool = False,
    ) -> tuple[list[dict[str, Any]], int]: ...

    def tasks_spend(
        self, tasks: Collection[str], since: float, *, named: Mapping[str, Mapping[str, Any]] | None = None
    ) -> dict[str, Spend]: ...
