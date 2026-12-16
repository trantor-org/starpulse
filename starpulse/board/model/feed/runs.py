"""Feed runs: why each adapter instance cannot be read."""

from starpulse.board.model.feed.follow import InstanceRuns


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
