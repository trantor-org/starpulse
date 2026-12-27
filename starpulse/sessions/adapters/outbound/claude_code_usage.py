"""The usage file an account's status line writes, and which accounts it leaves room on.

The file holds the JSON Claude Code hands its status line: `rate_limits`, with the `five_hour` and `seven_day` windows'
`used_percentage` and `resets_at` (epoch seconds). A window past its reset counts for nothing, and an account whose file
is missing or cannot be read counts as one with room. Only usage is read, never an account's credentials.
"""

import json
import logging
import math
from collections.abc import Sequence
from pathlib import Path

from starpulse.sessions.ports.harness import Account

logger = logging.getLogger(__name__)

#: The used percentage of a window at which an account takes no session until that window resets.
_FULL = 99.0
#: The used percentage at which an account gives way to one with every window under it.
_PREFERRED_UNDER = 95.0
_WINDOWS = ("five_hour", "seven_day")


def _windows(usage_file: str, now: float) -> dict[str, tuple[float, float]]:
    """Each window of `usage_file` not yet reset, as `(used percentage, reset epoch)`."""
    if not usage_file:
        return {}
    try:
        limits = json.loads(Path(usage_file).read_text()).get("rate_limits") or {}
        read = {
            name: (float(limits[name]["used_percentage"]), float(limits[name]["resets_at"]))
            for name in _WINDOWS
            if name in limits
        }
    except FileNotFoundError:  # no status line has run on the account yet
        return {}
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        logger.warning("cannot read the usage file %s: %s", usage_file, exc)
        return {}
    return {name: (used, resets) for name, (used, resets) in read.items() if resets > now}


def usage(usage_file: str, now: float) -> dict[str, dict[str, float]]:
    """Each window of `usage_file` not yet reset, as the status line names its values; empty when there is none."""
    return {
        name: {"used_percentage": used, "resets_at": resets}
        for name, (used, resets) in _windows(usage_file, now).items()
    }


def with_room(accounts: Sequence[Account], now: float) -> list[Account]:
    """Those of `accounts` with every window under full, best first: one with every window under the preferred share,
    then the one whose week resets soonest, else as listed."""
    ranked = []
    for account in accounts:
        windows = _windows(account.usage_file, now)
        used = max((used for used, _ in windows.values()), default=0.0)
        if used < _FULL:
            week = windows.get("seven_day", (0.0, math.inf))[1]
            ranked.append(((used >= _PREFERRED_UNDER, week), account))
    return [account for _, account in sorted(ranked, key=lambda item: item[0])]
