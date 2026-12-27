"""Feed runs: the change of why adapter instances cannot be read."""


class RunMethods:
    def errors_changed(self) -> None:
        """Publish why the instances cannot be read, as the database says now, after a change to it."""
        error = self._error()
        with self._lock:
            self._publish("error", {"error": error})
