"""A scratch history store holding the lane history of one task, for a test of a reader of a task's trajectory."""

from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import MetaData, Table, insert

from starpulse.contracts.tasks.classification import CHECKED
from starpulse.contracts.tasks.keys import key_parts
from starpulse.event_log.machines import machine_refs
from starpulse.history import HistoryStore
from starpulse.testing.store.event_log import migrated

__all__ = ["lane_history"]

_BLANKS: dict[type, object] = {str: "", list: [], dict: {}, bool: False, datetime: datetime.fromtimestamp(0, UTC)}


def lane_history(base: Path, task: str, moves: Sequence[tuple[float, str]]) -> HistoryStore:
    """A history store in `base` where `task` entered each lane of `moves` (epoch seconds, lane id), in order.

    The Board machine declares the lanes the moves name, in the order each first appears.
    """
    store = HistoryStore(migrated(f"sqlite:///{base / 'scratch.sqlite'}"), {})
    tasks = Table("tasks", MetaData(), autoload_with=store.engine)  # a lane change is kept by its task's row
    blank = {
        column.name: _BLANKS.get(column.type.python_type, 0)
        for column in tasks.c
        if not column.nullable and column.server_default is None
    }
    row = (
        blank
        | {field: values[0] for field, values in CHECKED.items() if field in blank}
        | key_parts(task)
        | {"id": task}
    )
    with store.engine.begin() as db:
        db.execute(insert(tasks), [row])
        machine_refs.declare(db, "board", list(dict.fromkeys(lane for _at, lane in moves)))
    for at, lane in moves:
        store.record_lane(f"{task}@{lane}@{at}", task, lane, at)
    return store
