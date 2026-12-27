"""What completed tasks spent per model and effort, a page of rows in one statement, and which completed tasks hold
spend."""

import json
from collections.abc import Collection, Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import Engine

from starpulse.contracts.requests.filters import Term
from starpulse.event_log.pinned import connected
from starpulse.event_log.tables import from_stored, machine_events, session_tasks, settled_spend, stored, task_spend

__all__ = ["Place", "completed_spend", "finished_spend", "settled_figures"]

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
#: One JSON array of the completed tasks of `{source}` that `{where}` keeps among `{among}`, oldest completion first.
_FINISHED = (
    "SELECT json_group_array(json_array(completed_on, task.id, key, title, kind, size) ORDER BY completed_on, task.id) "
    "FROM {source} WHERE completed_on IS NOT NULL AND {where} AND {among}"
)
#: Every task with its settled row if it has one, for a filter that names the ratio among other things; and the settled
#: tasks alone, which `CROSS JOIN` reads first. A filter that names no ratio reads `tasks` alone.
_WITH_SETTLED = f"tasks AS task LEFT JOIN {settled_spend.name} AS settled ON settled.task_id = task.id"
_SETTLED_TASKS = f"{settled_spend.name} AS settled CROSS JOIN tasks AS task ON task.id = settled.task_id"
_SETTLED = (
    "SELECT task_id, profile, ratio, wte, steps, steps_ratio, wps_ratio "
    f"FROM {settled_spend.name} WHERE task_id IN (SELECT value FROM json_each(:ids))"
)
#: The column each filtered field names.
_COLUMNS = {"completedOn": "task.completed_on", "normRatio": "settled.ratio"}
#: The tasks that hold any spend.
_HOLDING = (
    f"task.id IN (SELECT event.task_id FROM {task_spend.name} AS spent "
    f"CROSS JOIN {machine_events.name} AS event ON event.id = spent.machine_event_id)"
)


def completed_spend(
    engine: Engine, groups: Sequence[Sequence[Term]], after: Place | None, limit: int
) -> tuple[list[dict[str, Any]], int]:
    """The first `limit` rows past `after` of the spend of the tasks whose completion time meets `groups` (every group, by
    any one of its terms), oldest completion first, and how many rows there are in all."""
    params: dict[str, Any] = {"limit": limit}
    where = _clause(groups, params)
    following = "1"
    if after:
        params |= {"on": stored(after[0]), "task": after[1], "model": after[2], "effort": after[3]}
        following = f"({_ORDER}) > (:on, :task, :model, :effort)"
    statement = _SPEND.format(where=where, following=following)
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


def _clause(groups: Sequence[Sequence[Term]], params: dict[str, Any]) -> str:
    """`groups` over `_COLUMNS` as SQL, their values added to `params`."""
    where = []
    for group in groups:
        either = []
        for term in group:  # `op` is one `parse_filter` reads, and each is SQL's own for a time or a number
            name = f"at{len(params)}"
            params[name] = stored(term.value) if term.field == "completedOn" else term.value
            op = "IS NOT" if term.op == "!=" else term.op  # a task with no ratio is unlike every number
            either.append(f"{_COLUMNS[term.field]} {op} :{name}")
        where.append(f"({' OR '.join(either)})")
    return " AND ".join(where) or "1"


def finished_spend(engine: Engine, groups: Sequence[Sequence[Term]]) -> list[dict[str, Any]]:
    """The completed tasks that hold spend and meet `groups` over their completion time and settled ratio, oldest
    completion first. A group of ratio terms alone is met only by a settled task."""
    params: dict[str, Any] = {}
    where = _clause(groups, params)
    source, among = "tasks AS task", _HOLDING
    if any(all(term.field == "normRatio" for term in group) for group in groups):
        source, among = _SETTLED_TASKS, "1"  # a settled task holds spend
    elif any(term.field == "normRatio" for group in groups for term in group):
        source = _WITH_SETTLED
    with connected(engine) as db:
        held = db.exec_driver_sql(_FINISHED.format(source=source, where=where, among=among), params).scalar_one()
    return [
        {"completedOn": from_stored(on), "taskId": task, "key": key, "title": title, "kind": kind, "size": size}
        for on, task, key, title, kind, size in json.loads(held)
    ]


def settled_figures(engine: Engine, task_ids: Collection[str]) -> dict[str, dict[str, Any]]:
    """The figures each of `task_ids` settled with, by id; none for one that keeps no `settled_spend` row."""
    with connected(engine) as db:
        rows = db.exec_driver_sql(_SETTLED, {"ids": json.dumps(list(task_ids))}).mappings().all()
    return {row["task_id"]: dict(row) for row in rows}
