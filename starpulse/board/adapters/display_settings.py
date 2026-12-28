"""The Admin display and theme choices every device shares: the one row of `ui_preferences`."""

import logging
import time
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from typing import TYPE_CHECKING, Any

from starpulse.board.model.feed.keep import Keep
from starpulse.event_log.state.settings import UiPreferences

if TYPE_CHECKING:  # annotation only: the event log opens the database stack
    from starpulse.event_log.log.event_log import EventLog

logger = logging.getLogger(__name__)


class DisplaySettings:
    """What Admin kept for the display, the theme and the Board keeps; `starpulse-contracts` owns what a value may be."""

    def __init__(self, log: EventLog) -> None:
        self._log = log

    def holding(self) -> AbstractContextManager[None]:
        """Within the block, this row and the scheduler's settings and status are read once over one connection
        (`EventLog.holding`)."""
        return self._log.holding(preferences=True, status=True)

    def read(self) -> UiPreferences:
        try:
            return self._log.ui_preferences()
        except Exception as exc:  # fail closed: an unreadable row is no choice made
            logger.warning("display settings: reading the preferences failed: %s", exc)
            return UiPreferences()

    def patch(self, patch: Mapping[str, Any], *, judge_only: bool = False) -> None:
        """Keep `patch`, each a field of `UiPreferences`, over the row, or with `judge_only` keep nothing. A refused row
        raises a `ValueError`, the writer's, Pydantic's or `PreferencesRefused`, and changes nothing."""
        self._log.patch_ui_preferences(
            patch,
            lambda: UiPreferences.judged({**self.read().model_dump(), **patch}),
            judge_only=judge_only,
        )


def board_keeps(settings: DisplaySettings, *, ttl: float = 2.0) -> Callable[[], tuple[Keep, ...]]:
    """The keeps of the Star Map and the Kanban as Admin set them, read from `settings` at most every `ttl` seconds; a
    value Admin would refuse is no choice made, so the views keep their defaults."""
    held: tuple[float, tuple[Keep, ...]] | None = None

    def read() -> tuple[Keep, ...]:
        nonlocal held
        if held is None or time.monotonic() - held[0] >= ttl:
            kept = settings.read()
            held = (
                time.monotonic(),
                (Keep(kept.starmap_keep, kept.starmap_hours), Keep(kept.kanban_keep, kept.kanban_hours)),
            )
        return held[1]

    return read
