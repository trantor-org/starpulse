"""The machine rows a caller reads by task or inside a sliding window, kept current by the read model's change stream instead of read per call."""

from threading import RLock
from typing import Any

from starpulse.event_log.readmodel.read_model import ReadModel

_BATCH = 1000

Key = tuple[str, str]


class MachineIndex:
    """The rows read so far, current as of the last `sync`: a point read (`task`) and a window (`window`) each read the
    database once, then take every later change from the stream, so a read costs the rows that changed, not the rows held.
    `sync` is the only call that reads the change stream; the feed calls it once per `one_read`, not once per read."""

    def __init__(self, read_model: ReadModel) -> None:
        self._read_model = read_model
        self._lock = RLock()
        self._cursor: int | None = None
        self._points: dict[Key, dict[str, Any] | None] = {}
        self._windows: dict[str, dict[str, dict[str, Any]]] = {}
        self._floors: dict[str, float] = {}

    def sync(self) -> None:
        """Apply the rows the machines placed since the last sync to what is held."""
        with self._lock:
            position = self._read_model.machine_position()
            if self._cursor is None:
                self._cursor = position
                return
            cursor = self._cursor
            while True:
                batch = self._read_model.machine_changes(cursor, _BATCH)
                for machine, agent, seq in batch:
                    self._apply(machine, agent)
                    cursor = seq
                if len(batch) < _BATCH:
                    break
            self._cursor = max(cursor, position)

    def task(self, machine: str, task_id: str) -> dict[str, Any] | None:
        """The task as `machine` last placed it, None when it has not."""
        with self._lock:
            key = (machine, task_id)
            if key not in self._points:
                self._points[key] = self._read_model.machine_task(machine, task_id)
            return self._points[key]

    def window(self, machine: str, since: float) -> list[dict[str, Any]]:
        """The agents `machine` placed at or after `since`, in id order. A `since` that reaches back past what is held
        reads the rows whole; a later one drops those that fell behind it."""
        with self._lock:
            if since < self._floors.get(machine, float("inf")):
                rows = self._read_model.machine_tasks(machine, since)
                self._windows[machine] = {agent["id"]: agent for agent in rows}
            else:
                held = self._windows[machine]
                self._windows[machine] = {key: agent for key, agent in held.items() if agent["active"] >= since}
            self._floors[machine] = since
            return [agent for _, agent in sorted(self._windows[machine].items())]

    def _apply(self, machine: str, agent: dict[str, Any]) -> None:
        if (machine, agent["id"]) in self._points:
            self._points[machine, agent["id"]] = agent
        if machine in self._windows:
            self._windows[machine][agent["id"]] = agent
