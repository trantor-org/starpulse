"""The figures completed tasks settled with, a page of rows in one statement."""

import json
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import Engine

from starpulse.contracts.requests.filters import Term
from starpulse.event_log.database.pinned import connected
from starpulse.event_log.readmodel.filter_sql import clause
from starpulse.event_log.schema.tables import from_stored, settled_spend, stored

__all__ = ["finished_spend"]

#: The completed tasks with stored figures that `{where}` keeps; `CROSS JOIN` reads those rows first.
_SETTLED = (
    f"FROM {settled_spend.name} AS settled CROSS JOIN tasks AS task ON task.id = settled.task_id "
    "WHERE task.completed_on IS NOT NULL AND {where}"
)
#: Their count and one JSON array of the page's rows. The page is picked from `ix_tasks_completion` alone, so only its
#: own tasks' rows are read.
_FINISHED = (
    f"SELECT (SELECT count(*) {_SETTLED}), json_group_array(json_array(page.completed_on, page.task, task.key, "
    "task.title, task.kind, task.size, page.profile, quote(page.ratio), quote(page.wte), page.steps, "
    "quote(page.steps_ratio), quote(page.wps_ratio)) ORDER BY page.completed_on, page.task) "
    "FROM (SELECT task.completed_on, task.id AS task, settled.profile, settled.ratio, settled.wte, settled.steps, "
    f"settled.steps_ratio, settled.wps_ratio {_SETTLED} AND {{following}} "
    "ORDER BY task.completed_on, task.id LIMIT :limit) AS page CROSS JOIN tasks AS task ON task.id = page.task"
)
#: The column each filtered field names.
_COLUMNS = {"completedOn": "task.completed_on", "normRatio": "settled.ratio"}


def finished_spend(
    engine: Engine, groups: Sequence[Sequence[Term]], after: tuple[datetime, str] | None, limit: int
) -> tuple[list[dict[str, Any]], int]:
    """The first `limit` completed tasks past `after` (a completion time and task) that keep a `settled_spend` row and
    meet `groups` over their completion time and ratio, oldest completion first, each with the figures it settled with;
    and how many meet `groups` in all."""
    params: dict[str, Any] = {"limit": limit}
    where = clause(groups, params, _COLUMNS)
    following = "1"
    if after:
        params |= {"on": stored(after[0]), "task": after[1]}
        following = "(task.completed_on, task.id) > (:on, :task)"
    with connected(engine) as db:
        total, held = db.exec_driver_sql(_FINISHED.format(where=where, following=following), params).one()
    rows = [
        {
            "completedOn": from_stored(on),
            "taskId": task,
            "key": key,
            "title": title,
            "kind": kind,
            "size": size,
            "profile": profile,
            "normRatio": float(ratio),
            "wte": float(wte),
            "steps": steps,
            "stepsRatio": None if steps_ratio == "NULL" else float(steps_ratio),
            "wtePerStepRatio": None if per_step == "NULL" else float(per_step),
        }
        for on, task, key, title, kind, size, profile, ratio, wte, steps, steps_ratio, per_step in json.loads(held)
    ]
    return rows, total
