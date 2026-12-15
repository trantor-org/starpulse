"""The request the task actor has yet to answer: the newest `LaneRequested` a task's row holds."""

from typing import TYPE_CHECKING

from starpulse.board.model.writes import LaneRequest

if TYPE_CHECKING:  # annotation only: the engine opens the database stack, which the server loads late
    from sqlalchemy import Engine


class LaneRequests:
    """Reads each task's pending request from its row."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def pending(self, task: str, entered: float) -> LaneRequest | None:
        """The task's request when it came after the task entered its lane: a lane move supersedes a request, as does a
        newer one, and an answered one is no longer held."""
        from starpulse.event_log.readmodel import rows

        with self._engine.connect() as db:
            held = rows.lane_request(db, task)
        if held is None or held["at"] <= entered:
            return None
        return LaneRequest(held["kind"], held["by"], held["reason"], held.get("lane", ""), held["version"])
