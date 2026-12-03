"""How long a view keeps a finished card: the local day boundary and each view's keep policy."""

import math
from datetime import datetime
from typing import Any, NamedTuple
from zoneinfo import ZoneInfo

from starpulse.board.model.feed.shared import LIVE_WINDOW_S

_DAY_ZONE = ZoneInfo("America/Phoenix")  # the zone the Admin card and the page's `keptSince` name, whatever the host runs in


def local_midnight(at: float) -> float:
    """The start of the America/Phoenix day `at` falls in, in epoch seconds."""
    return datetime.fromtimestamp(at, _DAY_ZONE).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()


class Keep(NamedTuple):
    """How long one view keeps a finished card: until local midnight, for `hours`, or not at all (`off`)."""

    mode: str = "hours"
    hours: float = LIVE_WINDOW_S / 3600

    def since(self, now: float) -> float:
        """The earliest finish a card still counts from at `now`; infinity when none does."""
        if self.mode == "midnight":
            return local_midnight(now)
        return now - self.hours * 3600 if self.mode == "hours" else math.inf


def kept_keep(raw: Any) -> Keep:
    """The keep an Admin row holds for one view; a value Admin would refuse (`PUT /api/admin` takes `midnight`, `hours` or
    `off`, and 1 to 720 whole or fractional hours) is no choice made, so the default holds."""
    kept = raw if isinstance(raw, dict) else {}
    mode, hours = kept.get("keep", Keep().mode), kept.get("hours", Keep().hours)
    ok = mode in ("midnight", "hours", "off") and isinstance(hours, int | float) and not isinstance(hours, bool)
    return Keep(mode, hours) if ok and 1 <= hours <= 720 else Keep()
