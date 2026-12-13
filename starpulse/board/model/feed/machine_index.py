"""The machine rows a caller reads inside a sliding window, or again within one `one_read`, kept current by the
`machine:events` follower (`MachineDeltas`) instead of read per call."""

from threading import RLock
from typing import Any

from starpulse.event_log.readmodel.read_model import ReadModel

Key = tuple[str, str]


class MachineIndex:
    """Once a follower feeds it, a window (`window`) and a point read (`task`) each read the database once, then take every
    later change from `hold`, so a read costs the rows that changed, not the rows held. With no follower nothing would
    correct a held row, so both read the database."""

    def __init__(self, read_model: ReadModel) -> None:
        self._read_model = read_model
        self._lock = RLock()
        self._followed = False
        self._points: dict[Key, dict[str, Any] | None] = {}
        self._windows: dict[str, dict[str, dict[str, Any]]] = {}
        self._floors: dict[str, float] = {}

    def follow(self) -> None:
        """A follower now passes every row an event places to `hold`, so reads may be held."""
        self._followed = True

    def hold(self, machine: str, task: str, agent: dict[str, Any] | None) -> None:
        """Keep `agent`, the row `machine` now has for `task` (None: no row), in place of what is held."""
        name = agent["id"] if agent else task
        with self._lock:
            for key in {(machine, task), (machine, name)} & self._points.keys():
                self._points[key] = agent
            if (window := self._windows.get(machine)) is not None:
                if agent:
                    window[name] = agent
                else:
                    window.pop(name, None)

    def task(self, machine: str, task_id: str) -> dict[str, Any] | None:
        """The task as `machine` last placed it, None when it has not."""
        with self._lock:
            key = (machine, task_id)
            if not self._followed:
                return self._read_model.machine_task(machine, task_id)
            if key not in self._points:
                self._points[key] = self._read_model.machine_task(machine, task_id)
            return self._points[key]

    def window(self, machine: str, since: float) -> list[dict[str, Any]]:
        """The agents `machine` placed at or after `since`, in id order. A `since` that reaches back past what is held
        reads the rows whole; a later one drops those that fell behind it."""
        with self._lock:
            if not self._followed or since < self._floors.get(machine, float("inf")):
                rows = self._read_model.machine_tasks(machine, since)
                self._windows[machine] = {agent["id"]: agent for agent in rows}
            else:
                held = self._windows[machine]
                self._windows[machine] = {key: agent for key, agent in held.items() if agent["active"] >= since}
            self._floors[machine] = since
            return [agent for _, agent in sorted(self._windows[machine].items())]
