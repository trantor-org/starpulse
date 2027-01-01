"""The stored choice of which of a harness's accounts takes the next session."""

from enum import StrEnum
from typing import NamedTuple


class AccountRule(StrEnum):
    CLOSEST_REFRESH = "closestRefresh"
    HIGH_WATER = "highWater"
    ROUND_ROBIN = "roundRobin"
    MANUAL_TARGET = "manualTarget"


class OutOfUsage(StrEnum):
    """What a task does when its account runs out of usage."""

    SWITCH = "SWITCH"
    PAUSE = "PAUSE"


class Kept(NamedTuple):
    """The account a paused board keeps a task on."""

    harness: str
    account: str
    #: The session it asked about, else the task's last one.
    session: str
    #: Why a start of the task waits; "" once the account has usage again.
    waits: str
    #: The epoch at which the account has usage again; 0 once it has.
    resets: float = 0.0
    #: What the task's card says it awaits, the account and when it resets; "" once it has usage again.
    chip: str = ""


class Unopened(NamedTuple):
    """A start as it stood before it opened anything: what the start itself then changes."""

    verb: str
    #: Whether it names a harness.
    named: bool
    #: Whether its task was Ready.
    ready: bool
    #: The epoch it was first judged at; a session bound from then on may be its own.
    at: float


class OutWarning(NamedTuple):
    """What a paused board says of a start it keeps on a harness out of usage."""

    harness: str
    #: The epoch at which that harness has usage again, 0 when it is not known.
    until: float
    text: str


class AccountChoice(NamedTuple):
    rule: AccountRule = AccountRule.CLOSEST_REFRESH
    #: The mark of `HIGH_WATER`; the other rules ignore it.
    high_water_percent: int = 95
    #: The account `MANUAL_TARGET` takes; empty names none.
    target: str = ""
    #: The account `ROUND_ROBIN` took last.
    turn: str = ""
    out_of_usage: OutOfUsage = OutOfUsage.SWITCH
