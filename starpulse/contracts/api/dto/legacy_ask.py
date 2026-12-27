"""The paragraph a park and an answer sent before the operator's ask travelled typed, accepted until `UNTIL`.

Expand/contract (AIP-180): a checkout older than that change keeps parking for the window. Its paragraph is kept whole as
what happened, since nothing reads fields out of it. Once the window ends this module and its one caller are deleted.
"""

from collections.abc import Mapping
from datetime import UTC, date, datetime
from typing import Any

from starpulse.contracts.tasks.operator_ask import unasked

__all__ = ["UNTIL", "accepting", "typed"]

#: The last day the paragraph is accepted: 14 days after the rename.
UNTIL = date(2026, 12, 27)


def accepting() -> bool:
    return datetime.now(UTC).date() <= UNTIL


def typed(changes: Mapping[str, Any]) -> Mapping[str, Any]:
    """`changes` with a park's `needsAttention` paragraph as its `ask` (a blank one clears the ask), and an answer's
    paragraph `ask` left out: the answer meets the stored ask."""
    held = dict(changes)
    if isinstance(paragraph := held.get("needsAttention"), str):
        del held["needsAttention"]
        held["ask"] = unasked(paragraph) if paragraph.strip() else None
    if isinstance(answer := held.get("answer"), Mapping) and isinstance(answer.get("ask"), str):
        held["answer"] = {name: value for name, value in answer.items() if name != "ask"}
    return held
