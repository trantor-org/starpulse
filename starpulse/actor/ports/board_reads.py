"""The Board rows the task actor reads beside the feed: a task's pending request and its stored links."""

from collections.abc import Sequence
from typing import Protocol

from starpulse.board.model.writes import LaneRequest

__all__ = ["LaneRequestReads", "LinkRef", "TaskLinkReads"]


class LaneRequestReads(Protocol):
    def pending(self, task: str, entered: float) -> LaneRequest | None:
        """The request `task` holds unanswered since it entered its lane at `entered`."""
        ...


class LinkRef(Protocol):
    @property
    def ref(self) -> str:
        """What the link names, as `change:github:owner/name:7`."""
        ...


class TaskLinkReads(Protocol):
    def of(self, task: str, role: str) -> Sequence[LinkRef]:
        """The links of `role` the task of UUID `task` has, oldest first."""
        ...

    def delivering(self, ref: str) -> str | None:
        """The UUID of the one task that delivers `ref`, or None."""
        ...
