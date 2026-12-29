"""The ports of the `events` consumer: how a delivery is settled, the ingest it posts to, and the links from a pull request to a task."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from starpulse.github.model.delivery import Delivery

__all__ = ["Entry", "EveryLink", "Head", "Ingest", "Links", "Published", "Reader", "Settles"]


@dataclass(frozen=True)
class Entry:
    """A delivery due for an attempt, with the attempts already spent on it and the time its row was saved."""

    delivery: Delivery
    attempts: int
    received_at: float = 0.0


class Settles(Protocol):
    """What a consumer records of a delivery it attempted."""

    def complete(self, delivery_id: str) -> None: ...

    def skip(self, delivery_id: str, reason: str) -> None: ...

    def defer(self, delivery_id: str, error: str, until: float) -> None:
        """Leave the delivery pending, with no attempt spent, until epoch second `until`."""
        ...

    def fail(self, delivery_id: str, error: str, *, fatal: bool = False) -> str:
        """Count a failed attempt and return the new status: `pending` with the next attempt after the backoff, or
        `dead` once the budget is spent or at once when `fatal`."""
        ...


class Ingest(Protocol):
    def post(self, event: dict[str, Any]) -> int:
        """The HTTP status the ingest answered, or 0 when it could not be reached."""
        ...


class Links(Protocol):
    def task_for(self, repository: str, number: int) -> str | None:
        """The task with a link to the pull request, or `None`."""
        ...


class EveryLink(Links, Protocol):
    """`Links`, which also knows the links of archived and finished tasks."""

    def linked(self, repository: str, number: int) -> bool:
        """Whether any task links the pull request, an archived or finished one too."""
        ...


#: The data of the last rollup published for a (task, repository, pull request number), or None.
Published = Callable[[str, str, int], Mapping[str, Any] | None]


@dataclass(frozen=True)
class Head:
    """An open pull request whose head is the commit a check was reported on."""

    number: int
    base: str
    draft: bool
    ref: str = ""
    """The head branch, empty when the read named none."""


class Reader(Protocol):
    """The GitHub reads a head's rollup makes."""

    def pulls(self, repository: str, sha: str) -> list[Head]:
        """The open pull requests whose head commit is `sha`."""
        ...

    def required(self, repository: str, base: str) -> frozenset[str]:
        """The contexts the rules of branch `base` require."""
        ...

    def results(self, repository: str, sha: str, required: frozenset[str] = frozenset()) -> dict[str, str]:
        """The state of each check posted on `sha`, by name; once check runs post every `required` context, no
        commit status is read."""
        ...
