"""Whether a task is held from Done until its work merges: a policy's `await_merge` binding's condition holds for it.

The write rules judge the same conditions over the record a write leaves."""

import json
from collections.abc import Callable, Collection, Iterator, Mapping
from functools import lru_cache
from typing import Any

from _starpulse_machines import Conditions

from starpulse.board.model.bindings import Hold
from starpulse.board.model.task_fields import RECORD_FIELDS
from starpulse.contracts.tasks.classification import SHAPE

__all__ = ["holding"]


def _fields(block: Mapping[str, Any]) -> Iterator[str]:
    if "subject" in block:
        yield block["field"]
        return
    for blocks in block.values():
        for each in blocks or ():
            yield from _fields(each)


@lru_cache(maxsize=64)
def _compiled(hold: str) -> tuple[Conditions, int, frozenset[str]]:
    conditions, document = Conditions(), json.loads(hold)
    return conditions, conditions.add(hold), frozenset(_fields(document))


def holding(holds: Collection[Hold], task: Mapping[str, Any], stored: Callable[[], Mapping[str, Any]]) -> str | None:
    """The name of the first of `holds` whose condition holds for `task`, a task as the feed serves it, None when none
    does. `stored` reads the task's row, called only for a hold that tests a field the feed leaves out."""
    for hold in holds:
        conditions, number, fields = _compiled(hold.condition)
        keys = {field: RECORD_FIELDS.get(field, field) for field in fields}
        # the feed leaves out a `SHAPE` field only where the row holds none either
        left_out = any(key not in task and key not in SHAPE for key in keys.values())
        held = {**stored(), **task} if left_out else task
        record = {field: held.get(key) for field, key in keys.items()}
        if conditions.holds(number, json.dumps({"task": [record]}, default=str)):
            return hold.name
    return None
