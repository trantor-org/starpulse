"""The Admin display and theme choices every device shares: the one row of `ui_preferences`."""

import logging
from collections.abc import Mapping
from contextlib import AbstractContextManager
from typing import TYPE_CHECKING, Any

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
