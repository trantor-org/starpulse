"""The SQL of the relations between Tasks: each wait of `task_waits` on a Task and each row of `task_relations`, ordered
by the Task's key, then what it follows, what caused it and its waits in the order they were added."""

from collections.abc import Sequence
from typing import Any

from starpulse.contracts.requests.filters import Term
from starpulse.event_log.readmodel.tables import criteria, task_relations, task_waits, tasks, wait_criteria

_KEY, _UUID = tasks.c.id.name, tasks.c.uuid.name
_TASKS = f'"{tasks.name}"'

#: The criterion a wait narrows to: the lowest number of those it names, null for a wait on the whole Task.
_CRITERION = (
    f'(SELECT min(c."n") FROM "{wait_criteria.name}" AS w JOIN "{criteria.name}" AS c '
    'ON c."id" = w."task_criterion_id" WHERE w."task_wait_id" = d."id")'
)
#: The columns carry the response's field names.
_WAITS = (
    f"""SELECT d."id" AS id, 'WAITS_ON' AS type, t."{_UUID}" AS taskId, t."{_KEY}" AS taskKey, r."{_UUID}" AS relatedTaskId, """
    f'r."{_KEY}" AS relatedTaskKey, {_CRITERION} AS criterion, d."source" AS source, d."met" AS done, d."n" AS n '
    f'FROM "{task_waits.name}" AS d JOIN {_TASKS} AS t ON t."{_UUID}" = d."task_id" '
    f'JOIN {_TASKS} AS r ON r."{_UUID}" = d."depends_on_task_id"'
)
#: The non-blocking relations, whose `n` is below every wait's, a `FOLLOWS` before a `CAUSED_BY`.
_RELATED = (
    f"""SELECT d."id", d."type", t."{_UUID}", t."{_KEY}", r."{_UUID}", r."{_KEY}", NULL, NULL, NULL, """
    f"""CASE d."type" WHEN 'FOLLOWS' THEN -2 ELSE -1 END """
    f'FROM "{task_relations.name}" AS d JOIN {_TASKS} AS t ON t."{_UUID}" = d."task_id" '
    f'JOIN {_TASKS} AS r ON r."{_UUID}" = d."related_task_id"'
)


# The stored ids of the Task the parameters `name` name, by its key or its UUID.
def _named(name: str) -> str:
    return f'SELECT "{_UUID}" FROM {_TASKS} WHERE "{_KEY}" = :{name}k OR "{_UUID}" = :{name}u'


# Both sides of the union, each keeping what `groups` name, and the parameters they bind. `done` is null for a relation
# that blocks nothing, so no `done` term keeps one.
def _union(groups: Sequence[Sequence[Term]]) -> tuple[str, dict[str, Any]]:
    waits, related, params = [], [], {}
    for g, group in enumerate(groups):
        waiting, relating = [], []
        for n, (field, _, value) in enumerate(group):
            name = f"p{g}_{n}"
            if field == "done":
                params[name] = value
                waiting.append(f'd."met" = :{name}')
                relating.append("0")
                continue
            params |= {f"{name}k": value.upper(), f"{name}u": value.lower()}
            if field == "taskId":
                waiting.append(f'd."task_id" IN ({_named(name)})')
                relating.append(f'd."task_id" IN ({_named(name)})')
            else:
                waiting.append(f'd."depends_on_task_id" IN ({_named(name)})')
                relating.append(f'd."related_task_id" IN ({_named(name)})')
        waits.append(f"({' OR '.join(waiting)})")
        related.append(f"({' OR '.join(relating)})")
    waited, linked = (f" WHERE {' AND '.join(each)}" if each else "" for each in (waits, related))
    return f"({_WAITS}{waited} UNION ALL {_RELATED}{linked})", params


def page(
    groups: Sequence[Sequence[Term]], after: tuple[str, int, str, str] | None, limit: int
) -> tuple[str, dict[str, Any]]:
    """At most `limit` relations `groups` keep that follow the place `after`, a task key, wait number, related key and
    type: the SQL and its parameters. Each row's `n` is that number, below every wait's for a relation that blocks
    nothing."""
    union, params = _union(groups)
    past = ""
    if after is not None:
        params |= dict(zip(("after_task", "after_n", "after_related", "after_type"), after, strict=True))
        past = " WHERE (taskKey, n, relatedTaskKey, type) > (:after_task, :after_n, :after_related, :after_type)"
    sql = f"SELECT * FROM {union}{past} ORDER BY taskKey, n, relatedTaskKey, type LIMIT :limit"
    return sql, params | {"limit": limit}


def count(groups: Sequence[Sequence[Term]]) -> tuple[str, dict[str, Any]]:
    """How many relations `groups` keep: the SQL and its parameters."""
    union, params = _union(groups)
    return f"SELECT count(*) FROM {union}", params
