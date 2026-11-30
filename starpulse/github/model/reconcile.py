"""What the start-up redelivery decides from what GitHub lists: which failed deliveries to ask for again."""

from collections.abc import Iterable
from datetime import datetime
from typing import Any

__all__ = ["epoch", "redeliveries"]


def epoch(stamp: str) -> float:
    """The Unix time of an ISO-8601 timestamp as GitHub writes it."""
    return datetime.fromisoformat(stamp).timestamp()


def redeliveries(attempts: Iterable[dict[str, Any]], held: set[str]) -> list[dict[str, Any]]:
    """The attempt to redeliver for each GUID in `attempts` that is not in `held`: its newest, unless one of its attempts
    was answered 2xx, which the listener gives only to a delivery it saved or chose to ignore. A failed redelivery is
    asked again at the next start, until one attempt is answered."""
    by_guid: dict[str, list[dict[str, Any]]] = {}
    for attempt in attempts:
        by_guid.setdefault(attempt["guid"], []).append(attempt)
    return [
        max(tries, key=lambda attempt: epoch(attempt["delivered_at"]))
        for guid, tries in by_guid.items()
        if guid not in held and not any(200 <= attempt["status_code"] < 300 for attempt in tries)
    ]
