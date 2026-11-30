"""The Admin display and theme choices every device shares: one JSON value kept in the history store."""

import logging
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from starpulse.board.model.feed.keep import Keep, kept_keep

if TYPE_CHECKING:  # annotation only: the event log opens the database stack
    from starpulse.event_log.event_log import EventLog

logger = logging.getLogger(__name__)

KEY = "admin.display"


class DisplaySettings:
    """What Admin kept for `display` and `theme`, read back as it was written; the request models own what a value may be."""

    def __init__(self, log: EventLog) -> None:
        self._log = log

    def read(self) -> dict[str, Any]:
        try:
            value = self._log.setting(KEY)
        except Exception as exc:  # fail closed: an unreadable value is no choice made
            logger.warning("display settings: reading %s failed: %s", KEY, exc)
            return {}
        return value if isinstance(value, dict) else {}

    def write(self, value: dict[str, Any]) -> None:
        self._log.set_setting(KEY, value)


def board_keeps(settings: DisplaySettings, *, ttl: float = 2.0) -> Callable[[], tuple[Keep, ...]]:
    """The keeps of the Star Map and the Kanban as Admin set them, read from `settings` at most every `ttl` seconds; a
    value Admin would refuse is no choice made, so the views keep their defaults."""
    held: tuple[float, tuple[Keep, ...]] | None = None

    def read() -> tuple[Keep, ...]:
        nonlocal held
        if held is None or time.monotonic() - held[0] >= ttl:
            board = settings.read().get("board")
            board = board if isinstance(board, dict) else {}
            held = (time.monotonic(), tuple(kept_keep(board.get(view)) for view in ("starmap", "kanban")))
        return held[1]

    return read
