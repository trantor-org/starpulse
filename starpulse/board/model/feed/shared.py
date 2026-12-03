"""Feed constants, helpers and the protocols the feed's other modules share."""

import logging
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:  # annotation only: the event log opens the database stack
    from pydantic import BaseModel


#: Whether a restart resends this feed kind. Only `snapshot`: a reconnecting page needs the Board
#: the replay built. Every other kind is a delta of that Board, so resending it would make consumers act twice.
FEED_EVENT_RESEND = {
    "snapshot": True,
    "task": False,
    "move": False,
    "pulls": False,
    "claim": False,
    "verdict": False,
    "dags": False,
    "ledgers": False,
    "scheduler": False,
}

# The feed's name, not this module's: operators and a host project's tests filter the feed's records by it.
logger = logging.getLogger("starpulse.board.model.board_feed")

# The runs instance pushed workflows belong to, so the page names them `pushed/<workflow>`.
PUSHED_INSTANCE = "pushed"

#: How long a running reader waits after a change before it saves the Board, in seconds, so a burst is one save; a
#: restart reads again what arrived since.
SAVE_DEBOUNCE = 300.0

#: How far back a task's entry into a lane is an occurrence a run can pair with, in seconds: as far as a tied workflow's recent runs reach.
LEDGER_WINDOW = 86400.0


#: The link roles that tie a pull request to a task: `delivers` the one it ships through, `cites` any other it names.
LINKED = ("delivers", "cites")
DELIVERS = ("delivers",)


#: How long a Done Task stays in the snapshot, with its jobs and machine instances, after it finishes.
LIVE_WINDOW_S = 24 * 3600


def entry_position(entry_id: str) -> int:
    """The log id of an entry id, `7` or the `7-0` a stream of the retired Redis form named it."""
    return int(entry_id.partition("-")[0])


class LaneRecorder(Protocol):
    """Where a feed keeps each lane change it applies, idempotent on the event id (`HistoryStore`)."""

    def record_lane(
        self,
        event_id: str,
        task: str,
        status: str,
        at: float,
        *,
        event: Mapping[str, Any] | None = None,
        connection: Any = None,
    ) -> bool | None:
        """Keep one lane change, and with it the lane `event` (the `board:lanes` fields) in the same transaction, the
        caller's `connection` when given; True when it wrote a row, False for a repeat of the task's last lane or a known id."""


class BoardStore(Protocol):
    """Where a feed keeps the Board it saved: the event log's `Checkpoints`, or any store that holds one per name."""

    def load(self, name: str, model: type[BaseModel] | None = None) -> tuple[int | None, BaseModel | None]: ...

    def save(self, name: str, position: int, model: BaseModel | None = None, *, conn: Any = None) -> None: ...
