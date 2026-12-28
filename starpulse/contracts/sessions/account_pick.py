"""The stored choice of which of a harness's accounts takes the next session."""

from enum import StrEnum
from typing import NamedTuple


class AccountRule(StrEnum):
    CLOSEST_REFRESH = "closestRefresh"
    HIGH_WATER = "highWater"
    ROUND_ROBIN = "roundRobin"
    MANUAL_TARGET = "manualTarget"


class AccountChoice(NamedTuple):
    rule: AccountRule = AccountRule.CLOSEST_REFRESH
    #: The mark of `HIGH_WATER`; the other rules ignore it.
    high_water_percent: int = 95
    #: The account `MANUAL_TARGET` takes; empty names none.
    target: str = ""
    #: The account `ROUND_ROBIN` took last.
    turn: str = ""
