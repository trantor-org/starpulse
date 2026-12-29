"""What the usage an account's status line posted says of its room.

The usage is Claude Code's `rate_limits`: the `five_hour` and `seven_day` windows' `used_percentage` and `resets_at`
(epoch seconds). A window past its reset counts for nothing, and an account whose meter has no usage posted counts as
one with room.
"""

import math
from collections.abc import Mapping

from starpulse.sessions.ports.harness import Account, AccountUsage, Windows

#: The used percentage of a window at which an account takes no session until that window resets.
_FULL = 99.0


def unreset(windows: Windows, now: float) -> Windows:
    """The windows of a meter's posted usage that have not yet reset."""
    return {name: each for name, each in windows.items() if each["resets_at"] > now}


def account_usage(account: Account, usage: Mapping[str, Windows], now: float) -> AccountUsage:
    """What its meter's posted `usage` says of `account` now: its fullest window, and when its week resets."""
    windows = unreset(usage.get(account.meter, {}), now)
    used = max((each["used_percentage"] for each in windows.values()), default=0.0)
    week = windows["seven_day"]["resets_at"] if "seven_day" in windows else math.inf
    return AccountUsage(used, used >= _FULL, week)
