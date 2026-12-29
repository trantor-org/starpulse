"""The writes of a task's links."""

from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any, Protocol

from starpulse.board.model.task_links import StoredLink

if TYPE_CHECKING:
    from starpulse.event_log.writer.writes import PutTaskLink


class LinkWrites(Protocol):
    def put(
        self,
        task: str,
        role: str,
        ref: str,
        requested_by: str,
        answered: Callable[[PutTaskLink, StoredLink], Mapping[str, Any] | None] | None = None,
    ) -> tuple[StoredLink, bool]:
        """Store `ref` as a `role` link of the task with UUID `task`: the link and whether this call wrote it. Raises
        `DeliveredElsewhere`; `answered` may make the write itself."""
        ...

    def remove(self, task: str, role: str, ref: str, requested_by: str) -> StoredLink | None:
        """Remove the link and answer it as it was, or None when the task has no such link."""
        ...
