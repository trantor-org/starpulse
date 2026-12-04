"""The owner task of an incident: the one task its finders and the tasks it parks wait on."""

import logging
from collections.abc import Callable
from typing import Any

from starpulse.board import Board
from starpulse.contracts.api.dto.brief import Brief

logger = logging.getLogger(__name__)


def owner_creator(board: Board, actor: str) -> Callable[[str, str], str | None]:
    """The writer that files the owner of the incident `source` under `title` and answers its id, or None when the board
    refuses: the owner reads as `Brief` renders it, in the `@agent-standard-high` profile, labelled `incident`."""

    def create(title: str, source: str) -> str | None:
        brief = Brief.model_validate(
            {
                "outcome": f"What `{source}` broke is back to a working state.",
                "why": "A session found a fault that blocks others; sessions it blocks wait on this task.",
                "current_state": f"The fault is open under `{source}`.",
                "scope": [
                    "Restore service, or file the task that does.",
                    "File leftover work as a task with `--follows` naming this one and a `demand-failure` or "
                    "`demand-emergent` label, never as its dependency or criterion.",
                ],
                "out_of_scope": ["Fully resolving the fault.", "Work the fault does not block."],
                "blast_radius": {
                    "reach": 1,
                    "data": 0,
                    "undo": 0,
                    "detect": 0,
                    "note": "Sessions the fault blocks stay waiting.",
                },
                "stop_conditions": ["The cause lies outside this network."],
            }
        )
        details: dict[str, Any] = {
            "description": brief.render(None),
            "profile": "@agent-standard-high",
            "labels": ["incident"],
            "type": "bug",
            "source": source,
            "acceptanceCriteria": [
                f"What `{source}` broke answers again: a comment quotes the failed operation, run after the fix, "
                "and its successful result"
            ],
        }
        try:
            written = board.create(title, details, actor=actor)
        except Exception:  # a board that raises refuses like one that answers no
            logger.exception("the owner of the incident %s was not filed", source)
            return None
        if not written.ok:
            logger.warning("the owner of the incident %s was not filed: %s", source, written.output)
            return None
        return str(written.output)

    return create
