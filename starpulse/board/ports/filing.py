"""The creates of a board, as a caller composes and sends them."""

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from starpulse.board.model.feed.shared import LaneRecorder


class Filing(Protocol):
    def record(self, title: str, details: Mapping[str, Any], actor: str) -> dict[str, Any]:
        """The create of `title` to `send`, with no session, claim, block or lane record."""
        ...

    def send(
        self,
        tasks: list[dict[str, Any]],
        since: float,
        *,
        all_or_none: bool = False,
        lanes: LaneRecorder | None = None,
    ) -> list[dict[str, Any]]:
        """What was answered for each of `tasks`, each lane move kept by `lanes`; with `all_or_none` a refused one files
        none of them. One the validation profile refuses is answered `validation_profile` with its violations."""
        ...
