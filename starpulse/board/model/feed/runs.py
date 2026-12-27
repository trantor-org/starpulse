"""Feed runs: why each adapter instance cannot be read."""

from typing import TYPE_CHECKING

if TYPE_CHECKING:  # annotation only: the event log opens the database stack
    from starpulse.board.model.board_feed import BoardFeed
    from starpulse.contracts.tasks.task_keys import TaskKeys


class InstanceRuns:
    """The feed as one runs adapter instance sees it: it publishes its errors under its own name."""

    def __init__(self, feed: BoardFeed, instance: str) -> None:
        self._feed = feed
        self._instance = instance

    @property
    def keys(self) -> TaskKeys | None:
        """How the board names its tasks, which the adapter reads out of a workflow id, branch or title; None takes every key."""
        return self._feed.keys

    def set_error(self, error: str | None) -> None:
        self._feed.set_error(self._instance, error)


class RunMethods:
    def runs(self, instance: str) -> InstanceRuns:
        """Where the runs adapter instance `instance` publishes why it cannot be read."""
        return InstanceRuns(self, instance)

    def set_error(self, instance: str, error: str | None) -> None:
        """Take why `instance` cannot be read, or with None that it can, and publish it when it differs from before."""
        with self._lock:
            if self._runs_errors.get(instance) == error:
                return
            if error is None:
                self._runs_errors.pop(instance, None)
            else:
                self._runs_errors[instance] = error
            self._publish("error", {"error": self._error()})
