"""What the start-up redelivery decides from what GitHub lists: which failed deliveries to ask for again."""

from collections.abc import Iterable
from datetime import datetime
from typing import Any

__all__ = ["epoch", "redeliveries"]


def epoch(stamp: str) -> float:
    """The Unix time of an ISO-8601 timestamp as GitHub writes it."""
    return datetime.fromisoformat(stamp).timestamp()


def redeliveries(attempts: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """The attempt to redeliver for each GUID in `attempts`: its newest, unless one of its attempts was answered 2xx, which
    GitHub records only for a delivery the receiver published or chose to ignore. A failed redelivery is asked again at the
    next start, until one attempt is answered."""
    by_guid: dict[str, list[dict[str, Any]]] = {}
    for attempt in attempts:
        by_guid.setdefault(attempt["guid"], []).append(attempt)
    return [
        max(tries, key=lambda attempt: epoch(attempt["delivered_at"]))
        for tries in by_guid.values()
        if not any(200 <= attempt["status_code"] < 300 for attempt in tries)
    ]
