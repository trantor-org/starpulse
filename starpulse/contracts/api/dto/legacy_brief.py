"""The `brief` a create took before the description became plain Markdown, accepted until `UNTIL`.

Expand/contract (AIP-180): a client older than that change keeps filing tasks for the window; `CreateSpec` renders its
`brief` into the `description` the board stores. Once the window ends this module and its one caller are deleted, and a
`brief` is refused as any unknown field is, naming the client as stale.
"""

from collections.abc import Iterable, Mapping
from datetime import UTC, date, datetime
from typing import Any

__all__ = ["UNTIL", "accepting", "description_of"]

#: The last day a create's `brief` is accepted: 14 days after the rename.
UNTIL = date(2026, 12, 24)


def accepting() -> bool:
    return datetime.now(UTC).date() <= UNTIL


def description_of(brief: Mapping[str, Any], follows: str | None) -> str:
    """The description's sections in template order; `follows` is the finished task the new one picks up from."""
    radius = brief.get("blast_radius") or {}
    terms = (f"**{t.get('term')}**: {t.get('meaning')}" for t in brief.get("terms") or ())
    blast = (
        f"reach {radius.get('reach')} · data {radius.get('data')} · undo {radius.get('undo')} · detect "
        f"{radius.get('detect')}. {radius.get('note')}"
        if radius
        else ""
    )
    sections = [
        ("Outcome", brief.get("outcome")),
        ("Why", brief.get("why")),
        ("Follows", follows),
        ("Current State", brief.get("current_state")),
        ("Terms", _bullets(terms)),
        ("Example", brief.get("example")),
        ("Scope", _bullets(brief.get("scope") or ())),
        ("Out of Scope", _bullets(brief.get("out_of_scope") or ())),
        ("Blast Radius", blast),
        ("Rollback", brief.get("rollback")),
        ("Stop Conditions", _bullets(brief.get("stop_conditions") or ())),
        ("Open Questions", _bullets(brief.get("open_questions") or ())),
        ("Cited", _bullets(brief.get("cited") or ())),
    ]
    return "\n\n".join(f"## {name}\n\n{body}" for name, body in sections if body)


def _bullets(items: Iterable[str]) -> str:
    return "\n".join(f"- {item}" for item in items)
