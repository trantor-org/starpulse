"""Give every open Needs attention Task a typed ask, and each `operator_answer` criterion the typed ask it displayed.

A Task with no ask takes one holding its description's `## Needs attention` paragraph whole; one with neither is left
as it is and reported legacy by id. A criterion written before the ask was stored typed holds its paragraph: it takes
the row's ask when that ask displays the same paragraph, and keeps the text otherwise, which no answer matches. The
release before this one reads a typed criterion as another ask than its own, so it only writes the criterion again.

Revision ID: d8f4b2a6c1e3
Revises: a9c4e7b2d513
"""

import json
import logging
import re
from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op

revision: str = "d8f4b2a6c1e3"
down_revision: str | tuple[str, ...] | None = "a9c4e7b2d513"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_SECTION = re.compile(r"(?ms)^## Needs attention[ \t]*$(.*?)(?=^## |\Z)")
_MARKER = re.compile(r"<!--.*?-->", re.DOTALL)

logger = logging.getLogger("alembic.runtime.migration")


def _loaded(value: Any) -> Any:
    return json.loads(value) if isinstance(value, str) else value


def _words(text: str) -> str:
    """`text` with every run of whitespace, a no-break space included, as one space."""
    return " ".join(text.split())


def _displayed(ask: dict[str, Any]) -> str:
    """The paragraph of `ask` as the releases that stored it on a criterion wrote it, frozen here."""
    lead = f"{ask['happened'].rstrip('. ')}. Blocker: {ask['blocker'].rstrip('. ')}."
    return _words(f"{lead} Options: {'; '.join(ask['options'])}. {ask['question']}")


def upgrade() -> None:
    bind = op.get_bind()
    query = (
        'SELECT id, "key", description, ask, start_criteria, archived_at,'
        " state_id IN (SELECT id FROM machine_states WHERE role = 'attention') AS attended FROM tasks"
    )
    for row in bind.execute(sa.text(query)).all():
        ask, criteria = _loaded(row.ask), _loaded(row.start_criteria) or []
        changed: dict[str, Any] = {}
        if not ask and row.attended and row.archived_at is None:
            found = _SECTION.search(row.description)
            if paragraph := _words(_MARKER.sub("", found[1])) if found else "":
                ask = changed["ask"] = {
                    "happened": paragraph,
                    "blocker": "its text names no blocker",
                    "options": ["Resume the work", "Close the task"],
                    "question": "Which should it be?",
                }
            else:
                logger.warning(
                    "legacy: %s is in Needs attention with no ask and no paragraph to make one from", row.key
                )
        for entry in criteria if isinstance(criteria, list) else []:
            stored = entry.get("ask") if isinstance(entry, dict) else None
            typable = isinstance(ask, dict) and isinstance(stored, str) and entry["kind"] == "operator_answer"
            if typable and _words(stored) == _displayed(ask):
                entry["ask"] = ask
                changed["start_criteria"] = criteria
        if changed:
            assigned = ", ".join(f"{column} = :{column}" for column in changed)
            values = {column: json.dumps(value) for column, value in changed.items()}
            update = sa.text(f"UPDATE tasks SET {assigned} WHERE id = :id")  # noqa: S608 -- columns named here
            bind.execute(update, {**values, "id": row.id})


def downgrade() -> None:
    """Nothing to undo: the release before reads the typed ask, and writes its criterion's paragraph again."""
