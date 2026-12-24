"""What completed tasks spent per model and effort, a page of rows in one statement."""

import json
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import Engine

from starpulse.contracts.filters import Term
from starpulse.event_log.pinned import connected
from starpulse.event_log.tables import from_stored, machine_events, session_tasks, stored, task_spend

__all__ = ["Place", "completed_spend"]

#: A row's place in the order: its task's completion time, the task, the model and the effort (empty for none).
Place = tuple[datetime, str, str, str]

_ORDER = "completed_on, task, model, effort"
#: `held`: each completed task's spend `{where}` keeps, one row per model and effort; a compaction alone names no model.
#: The answer is the count of `held` and one JSON array of the page's rows: SQLite gives up Python's interpreter lock at
#: each row it steps. `CROSS JOIN` reads the tasks first, so a window reads its own events and not all history.
_SPEND = (
    "WITH held AS MATERIALIZED (SELECT task.completed_on, task.id AS task, spent.model, spent.effort, task.kind, "
    "task.size, SUM(spent.steps) AS steps, SUM(spent.wte) AS wte, MIN(event.occurred_on) AS first_on, "
    f"(SELECT count(*) FROM {session_tasks.name} AS bound "
    "WHERE bound.task_id = task.id AND bound.at <= task.completed_on) AS sessions "
    f"FROM tasks AS task CROSS JOIN {machine_events.name} AS event ON event.task_id = task.id "
    f"CROSS JOIN {task_spend.name} AS spent ON spent.machine_event_id = event.id "
    "WHERE task.completed_on IS NOT NULL AND spent.model != '' AND {where} "
    "GROUP BY task.id, spent.model, spent.effort) "
    "SELECT (SELECT count(*) FROM held), json_group_array(json_array(completed_on, task, model, effort, kind, size, "
    f"steps, quote(wte), first_on, sessions) ORDER BY {_ORDER}) "
    f"FROM (SELECT * FROM held WHERE {{following}} ORDER BY {_ORDER} LIMIT :limit)"
)


def completed_spend(
    engine: Engine, groups: Sequence[Sequence[Term]], after: Place | None, limit: int
) -> tuple[list[dict[str, Any]], int]:
    """The first `limit` rows past `after` of the spend of the tasks whose completion time meets `groups` (every group, by
    any one of its terms), oldest completion first, and how many rows there are in all."""
    params: dict[str, Any] = {"limit": limit}
    where = []
    for group in groups:
        either = []
        for term in group:  # `op` is one `parse_filter` reads, and each is SQL's own for a time
            name = f"at{len(params)}"
            params[name] = stored(term.value)
            either.append(f"task.completed_on {term.op} :{name}")
        where.append(f"({' OR '.join(either)})")
    following = "1"
    if after:
        params |= {"on": stored(after[0]), "task": after[1], "model": after[2], "effort": after[3]}
        following = f"({_ORDER}) > (:on, :task, :model, :effort)"
    statement = _SPEND.format(where=" AND ".join(where) or "1", following=following)
    with connected(engine) as db:
        total, held = db.exec_driver_sql(statement, params).one()
    rows = [
        {
            "completedOn": from_stored(completed),
            "taskId": task,
            "model": model,
            "effort": effort or None,
            "kind": kind,
            "size": size,
            "steps": steps,
            "wte": float(wte),
            "firstSpendOn": from_stored(first),
            "sessions": sessions,
        }
        for completed, task, model, effort, kind, size, steps, wte, first, sessions in json.loads(held)
    ]
    return rows, total
