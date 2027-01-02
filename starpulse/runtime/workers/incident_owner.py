"""The owner task of an incident: the one task its finders and the tasks it parks wait on."""

import logging
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from starpulse.contracts.values.task_values import EffortLevel, ModelClass
from starpulse.event_log.tasks.incident_scope import incident_name

if TYPE_CHECKING:
    from starpulse.board import NativeBoard

logger = logging.getLogger(__name__)


def owner_details(source: str, report: str = "") -> dict[str, Any]:
    """The create fields of the owner task of the incident `source`, its finder stating `report`."""
    failure = f"\n\n{report}" if report else ""
    named = incident_name(source)
    description = f"""## Outcome

What `{named}` broke is back to a working state.

## Why

A session found a fault that blocks others; sessions it blocks wait on this task.

## Current State

The fault is open under `{named}`.{failure}

## Scope

- Restore service, or file the task that does.
- Once the fault is fixed, tick the criterion with `board_check` and evidence, then record the final summary: a comment
  alone leaves the task open, and the task actor closes it Done only from the checked criterion and summary.
- File leftover work as a task with a `FOLLOWS` relation to this one, never as its dependency or criterion.

## Out of Scope

- Fully resolving the fault.
- Work the fault does not block.

## Blast Radius

reach 1 · data 0 · undo 0 · detect 0. Sessions the fault blocks stay waiting.

## Stop Conditions

- The cause lies outside this network."""
    return {
        "description": description,
        "kind": "execute",
        "size": 2,
        "model": ModelClass.STANDARD,
        "effort": EffortLevel.HIGH,
        "labels": ["incident"],
        "type": "bug",
        "source": source,
        "acceptanceCriteria": [f"The fix for `{named}` is shown on its branch: a test or replay of the failure passes"],
    }


def owner_creator(board: NativeBoard, actor: str) -> Callable[[str, str, str], str | None]:
    """The writer that files the owner of the incident `source` under `title`, stating the finder's `report`, and answers its id, or None when the board
    refuses: the owner reads as the description template has it, on model `standard` at effort `high`, labelled `incident`."""

    def create(title: str, source: str, report: str) -> str | None:
        try:
            written = board.create(title, owner_details(source, report), actor=actor, composed=True)
        except Exception:  # a board that raises refuses like one that answers no
            logger.exception("the owner of the incident %s was not filed", source)
            return None
        if not written.ok:
            logger.warning("the owner of the incident %s was not filed: %s", source, written.output)
            return None
        return str(written.output)

    return create
