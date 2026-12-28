"""How long a view keeps a finished card: the local day boundary and each view's keep policy."""

import math
from datetime import datetime
from typing import NamedTuple
from zoneinfo import ZoneInfo

from starpulse.board.model.feed.shared import LIVE_WINDOW_S
from starpulse.contracts.values.store_values import KeepMode


def local_midnight(at: float, zone: ZoneInfo) -> float:
    """The start of the `zone` day `at` falls in, in epoch seconds; the first of a midnight the clock reads twice."""
    return datetime.fromtimestamp(at, zone).replace(hour=0, minute=0, second=0, microsecond=0, fold=0).timestamp()


class Keep(NamedTuple):
    """How long one view keeps a finished card: until local midnight, for `hours`, or not at all (`off`)."""

    mode: str = KeepMode.HOURS
    hours: float = LIVE_WINDOW_S / 3600

    def since(self, now: float, zone: ZoneInfo) -> float:
        """The earliest finish a card still counts from at `now`, its day read in `zone`; infinity when none does."""
        if self.mode == KeepMode.MIDNIGHT:
            return local_midnight(now, zone)
        return now - self.hours * 3600 if self.mode == KeepMode.HOURS else math.inf
