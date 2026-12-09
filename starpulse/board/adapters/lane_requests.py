"""The request the task actor has yet to answer: the newest `LaneRequested` of a task's History, read from its stream."""

from typing import TYPE_CHECKING, Any

from starpulse.board.model.seam import LaneRequest

if TYPE_CHECKING:  # annotation only: the event store opens the database stack, which the server loads late
    from sqlalchemy import Engine

    from starpulse.event_log.store.event_store import EventStore

KIND = "task"


class LaneRequests:
    """Reads each task's pending request, rereading a stream only once it has grown."""

    def __init__(self, store: EventStore) -> None:
        self._store = store
        self._read: dict[str, tuple[int, LaneRequest | None, float]] = {}

    @classmethod
    def over(cls, engine: Engine) -> LaneRequests:
        """The reader of the History `engine` holds."""
        from starpulse.event_log.store.event_store import EventStore

        return cls(EventStore(engine))

    def pending(self, task: str, entered: float) -> LaneRequest | None:
        """The task's newest request when it came after the task entered its lane and no `LaneRequestSettled` answers it:
        a lane move supersedes a request, as does a newer one."""
        head = self._store.head(KIND, task)
        if (held := self._read.get(task)) is None or held[0] != head:
            held = self._read[task] = (head, *self._newest(task))
        return held[1] if held[1] is not None and held[2] > entered else None

    def _newest(self, task: str) -> tuple[LaneRequest | None, float]:
        asked = self._store.read_type(KIND, [task], "LaneRequested")[task]
        if not asked:
            return None, 0.0
        newest = asked[-1]
        settled = {
            event.payload["request"] for event in self._store.read_type(KIND, [task], "LaneRequestSettled")[task]
        }
        if newest.version in settled:
            return None, 0.0
        return _pending(newest.version, newest.payload), newest.at


def _pending(version: int, payload: Any) -> LaneRequest:
    return LaneRequest(payload["kind"], payload["by"], payload["reason"], payload.get("lane", ""), version)
