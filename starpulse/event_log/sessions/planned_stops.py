"""When StarPulse will stop each task's session: the task actor keeps the time while it holds a due stop back, and drops it
once it holds none."""

import logging
from collections.abc import Callable, Collection, Mapping

from starpulse.event_log.outbox.stream import Unavailable
from starpulse.event_log.state import kept
from starpulse.event_log.state.bucket import Bucket, Changes
from starpulse.event_log.wakes.wake import StopEvent

__all__ = ["PlannedStops", "keep", "load"]

logger = logging.getLogger(__name__)

#: The map of the `state` bucket: each task's key, to the epoch second its held stop is carried out.
_STOPS = "task-actor.stops"


def keep(state: Bucket, task: str, at: float | None) -> None:
    """Keep `at` as when `task`'s session is stopped, or with None say no stop is planned. Raises `Unavailable`."""
    kept.keep_entry(state, _STOPS, task, at)


def load(state: Bucket) -> dict[str, float]:
    """Every planned stop. Raises `Unavailable`."""
    return kept.load_map(state, _STOPS)


class PlannedStops:
    """A copy of every planned stop, current while `follow` runs, so no read of the sessions asks the bucket."""

    def __init__(self, state: Bucket) -> None:
        self._state = state
        self._at: dict[str, float] = {}
        try:
            self._load()
        except Unavailable:
            logger.warning("planned stops: not read, so no session shows one until the bucket answers", exc_info=True)

    def all(self) -> Mapping[str, float]:
        """Each task's key, to the epoch second its session is stopped."""
        return self._at

    def follow(self, stop: StopEvent, changed: Callable[[Collection[str]], None] = lambda _tasks: None) -> None:
        """Read the stops again now and at each change, until `stop`, then call `changed` with the tasks whose differ."""
        keys = f"{_STOPS}.>"

        def handle(_changes: Changes) -> None:
            before = self._at
            kept.retried(self._load, keys, stop)
            tasks = {task for task in before.keys() | self._at.keys() if before.get(task) != self._at.get(task)}
            kept.retried(lambda: changed(tasks), keys, stop)

        self._state.watch(handle, stop, keys)

    def _load(self) -> None:
        self._at = load(self._state)
