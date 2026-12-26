"""The time stamps StarPulse writes and reads: ISO 8601 text, epoch seconds and aware datetimes.

`iso_utc` writes epoch seconds as UTC to the second with a `Z`; `epoch_of` reads ISO 8601 text as epoch seconds and
raises `ValueError` on text it cannot parse. A naive stamp is read in the local zone, as `datetime.timestamp` reads it.
`utc` reads epoch seconds as the UTC datetime a stored or served time is; `.timestamp()` gives them back. `iso` writes a
datetime or epoch seconds as the ISO 8601 text with its offset that a response carries. `epochs` reads a response's
times back as epoch seconds, for a client that computes with them. `Stamp` is a stamp's text that keeps its datetime.
"""

import re
from datetime import UTC, datetime
from typing import Any


class Stamp(str):
    """The text of a time stamp, holding as `at` the aware datetime it was written from: a reader that wants the time
    takes it, for parsing local text back costs more than the rest of a comment and loses a repeated hour's offset."""

    __slots__ = ("at",)
    at: datetime


def iso_utc(at: float) -> str:
    return datetime.fromtimestamp(at, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def epoch_of(iso: str) -> float:
    return datetime.fromisoformat(iso).timestamp()


def utc(at: float) -> datetime:
    return datetime.fromtimestamp(at, UTC)


def iso(at: datetime | float) -> str:
    """The ISO 8601 text, with its offset, that a served time is: UTC with a `Z`, as a response model writes it."""
    return (utc(at) if isinstance(at, int | float) else at).astimezone(UTC).isoformat().replace("+00:00", "Z")


#: The names a served time is under, in the REST schemas (`tests/unit/contracts/test_stamps.py` holds them to
#: the schemas), and the names of a map of names to times.
TIME_FIELDS = frozenset(
    {
        "active",
        "activeOn",
        "archiveTime",
        "archivedOn",
        "at",
        "boundAt",
        "boundOn",
        "closedOn",
        "completeTime",
        "completedOn",
        "created",
        "createdOn",
        "endedOn",
        "entered",
        "enteredOn",
        "firstSpendOn",
        "lastHeardOn",
        "lastTurnAt",
        "lastTurnOn",
        "mergedOn",
        "occurredOn",
        "openedAt",
        "openedOn",
        "sampledAt",
        "sampledOn",
        "settledOn",
        "started",
        "until",
        "updatedAt",
        "updatedOn",
        "updated_at",
        "workable_since",
    }
)
TIME_MAPS = frozenset({"pauses"})
_SERVED = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)")


def _read(value: Any) -> Any:
    return epoch_of(value) if isinstance(value, str) and _SERVED.fullmatch(value) else value


def epochs(value: Any) -> Any:
    """`value`, a decoded response, with each served time (a `TIME_FIELDS` value in ISO 8601 text) as epoch seconds."""
    if isinstance(value, list):
        return [epochs(item) for item in value]
    if not isinstance(value, dict):
        return value
    return {
        key: (
            _read(item)
            if key in TIME_FIELDS
            else {name: _read(at) for name, at in item.items()}
            if key in TIME_MAPS and isinstance(item, dict)
            else epochs(item)
        )
        for key, item in value.items()
    }
