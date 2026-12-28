"""The scheduler's quiet hours: a daily window, set from StarPulse Admin and kept in the history store, in which the loop
admits nothing. Sessions already running continue, and the loop still finishes and settles them; only admission stops.
"""

import json
import logging
from dataclasses import asdict, dataclass
from datetime import datetime, time
from typing import Any
from zoneinfo import ZoneInfo

import _starpulse_scheduler

from starpulse.event_log.log.event_log import EventLog
from starpulse.scheduler.model.changes import record

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class QuietHours:
    """From `start` up to but not including `end`, both `HH:MM` on the wall clock of the IANA `timezone`.

    A window whose `end` comes before its `start` runs past midnight.
    """

    start: str
    end: str
    timezone: str

    def contains(self, at: float) -> bool:
        """Whether the epoch second `at` falls inside the window."""
        now = datetime.fromtimestamp(at, ZoneInfo(self.timezone)).time()
        start, end = time.fromisoformat(self.start), time.fromisoformat(self.end)
        return start <= now < end if start < end else now >= start or now < end


class QuietHoursSetting:
    """The window in the store, or none: with none, or one that cannot be read, the clock holds nothing back."""

    def __init__(self, log: EventLog) -> None:
        self.log = log

    def get(self) -> QuietHours | None:
        try:
            kept = self.log.scheduler_settings()
            if kept.quiet_start is None or kept.quiet_end is None or kept.quiet_timezone is None:
                return None
            return QuietHours(kept.quiet_start, kept.quiet_end, kept.quiet_timezone)
        except Exception as exc:  # an unreadable window is no window; the switch still decides
            logger.warning("StarPulse scheduler: reading the quiet hours failed: %s", exc)
            return None

    def state(self) -> dict[str, Any] | None:
        """The window as `GET /api/v1/admin` serves it, or None."""
        quiet = self.get()
        return None if quiet is None else asdict(quiet)

    def set(self, raw: object) -> None:
        """Keep `raw`, `{"start": "HH:MM", "end": "HH:MM", "timezone": "<IANA zone>"}`, as the window, or with None clear
        it; anything else raises a ValueError naming what is wrong and changes nothing."""
        old = self.state()

        def columns() -> dict[str, str | None]:
            return json.loads(_starpulse_scheduler.quiet_hours(json.dumps(raw, default=repr)))

        self.log.set_quiet_hours(raw, columns)
        record(self.log, "quiet_hours", old, self.state())
