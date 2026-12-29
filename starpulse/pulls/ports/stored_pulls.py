"""What the pull request store answers another context, and what a stored record says by itself. The composition root
hands the store in."""

import re
from collections.abc import Callable, Collection, Iterable
from typing import Any, Protocol

__all__ = [
    "DEFAULT_BASE",
    "PULL_URL",
    "AmendedPulls",
    "CitedPulls",
    "DeliveredPulls",
    "FollowedPulls",
    "PullFinds",
    "landed",
    "stored_pull",
]

PULL_URL = re.compile(r"https://github\.com/([^/\s]+/[^/\s]+)/pull/(\d+)/?")
DEFAULT_BASE = "main"


class PullFinds(Protocol):
    """The reads one stored pull request is judged by."""

    def find(
        self, repo: str | None = None, number: int | None = None, state: str | None = None, detailed: bool = False
    ) -> list[dict[str, Any]]:
        """The records matching every given filter, by repository then number, each with its `detail` when `detailed`."""
        ...

    def carried(self, repo: str, branch: str, base: str) -> bool:
        """Whether a merged pull request has carried `branch` of `repo` to `base`."""
        ...


class AmendedPulls(PullFinds, Protocol):
    """The store as a reader of the forge writes it: its records and the one change of a record."""

    def amend(self, repo: str, number: int, change: Callable[[dict[str, Any] | None], dict[str, Any] | None]) -> bool:
        """Save what `change` makes of the record, None for nothing; whether it saved one."""
        ...

    def repos(self) -> list[str]:
        """The repositories the store holds a record of."""
        ...


class DeliveredPulls(AmendedPulls, Protocol):
    """The store as a forge's deliveries write it."""

    def note_merge_webhook(self, repo: str, number: int, received_at: float) -> None:
        """Keep when the delivery of the pull request's merge was received; called before the merge is saved."""
        ...


class FollowedPulls(AmendedPulls, Protocol):
    """The store as the task actor follows it: its records, when they changed and the one change of a record."""

    @property
    def rev(self) -> int:
        """A count that moves with each change of a record."""
        ...

    def refresh(self, keys: Iterable[tuple[str, int]]) -> None:
        """Take the rows of `keys` (repository, number) another process saved."""
        ...

    def merge_webhook_at(self, repo: str, number: int) -> float | None:
        """When the delivery of the pull request's merge was received, None when none was."""
        ...


class CitedPulls(Protocol):
    """The read of several named pull requests at once."""

    def cited(self, keys: Collection[tuple[str, int]]) -> dict[tuple[str, int], dict[str, Any]]:
        """The stored records of `keys` (repository, number), by key."""
        ...


def stored_pull(store: PullFinds, url: str, detailed: bool = False) -> dict[str, Any] | None:
    """The store's record of the pull request at `url`, None when it holds none."""
    found = PULL_URL.fullmatch(url)
    records = store.find(repo=found[1], number=int(found[2]), detailed=detailed) if found else []
    return records[0] if records else None


def landed(store: PullFinds, record: dict[str, Any]) -> bool:
    """Whether a merged pull request's change is on `main`: it merged into `main`, or into a branch (a milestone's
    integration branch) that another merged pull request has since carried to `main`."""
    base = record["verdict"]["base"]
    return base == DEFAULT_BASE or store.carried(record["repo"], base, DEFAULT_BASE)
