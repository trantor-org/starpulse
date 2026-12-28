"""Which accounts the usage their status lines posted leaves room on.

The usage is Claude Code's `rate_limits`: the `five_hour` and `seven_day` windows' `used_percentage` and `resets_at`
(epoch seconds). A window past its reset counts for nothing, and an account whose meter has no usage posted counts as
one with room.
"""

import math
from collections.abc import Mapping, Sequence

from starpulse.sessions.ports.harness import Account, Windows

#: The used percentage of a window at which an account takes no session until that window resets.
_FULL = 99.0
#: The used percentage at which an account gives way to one with every window under it.
_PREFERRED_UNDER = 95.0


def unreset(windows: Windows, now: float) -> Windows:
    """The windows of a meter's posted usage that have not yet reset."""
    return {name: each for name, each in windows.items() if each["resets_at"] > now}


def with_room(accounts: Sequence[Account], usage: Mapping[str, Windows], now: float) -> list[Account]:
    """Those of `accounts` with every window under full, best first: one with every window under the preferred share,
    then the one whose week resets soonest, else as listed."""
    ranked = []
    for account in accounts:
        windows = unreset(usage.get(account.meter, {}), now)
        used = max((each["used_percentage"] for each in windows.values()), default=0.0)
        if used < _FULL:
            week = windows["seven_day"]["resets_at"] if "seven_day" in windows else math.inf
            ranked.append(((used >= _PREFERRED_UNDER, week), account))
    return [account for _, account in sorted(ranked, key=lambda item: item[0])]
