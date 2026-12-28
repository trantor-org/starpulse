"""The SQL of the relations between Tasks: each wait of `task_waits` on a Task, and each Task another follows, one row for
each pair and type, ordered by the Task's key, then its followed Task and its waits in the order they were added."""

from collections.abc import Sequence
from typing import Any

from starpulse.contracts.requests.filters import Term
from starpulse.event_log.readmodel.tables import criteria, task_waits, tasks, wait_criteria

_KEY, _UUID, _FOLLOWS = tasks.c.id.name, tasks.c.uuid.name, tasks.c.follows.name
_TASKS = f'"{tasks.name}"'

#: The criterion a wait narrows to: the lowest number of those it names, null for a wait on the whole Task.
_CRITERION = (
    f'(SELECT min(c."n") FROM "{wait_criteria.name}" AS w JOIN "{criteria.name}" AS c '
    'ON c."id" = w."task_criterion_id" WHERE w."task_wait_id" = d."id")'
)
#: The columns carry the response's field names.
_WAITS = (
    f"""SELECT 'WAITS_ON' AS type, t."{_UUID}" AS taskId, t."{_KEY}" AS taskKey, r."{_UUID}" AS relatedTaskId, """
    f'r."{_KEY}" AS relatedTaskKey, {_CRITERION} AS criterion, d."source" AS source, d."met" AS done, d."n" AS n '
    f'FROM "{task_waits.name}" AS d JOIN {_TASKS} AS t ON t."{_UUID}" = d."task_id" '
    f'JOIN {_TASKS} AS r ON r."{_UUID}" = d."depends_on_task_id"'
)
_FOLLOWED = (
    f"""SELECT 'FOLLOWS', t."{_UUID}", t."{_KEY}", r."{_UUID}", r."{_KEY}", NULL, NULL, NULL, -1 """
    f'FROM {_TASKS} AS t JOIN {_TASKS} AS r ON r."{_KEY}" = t."{_FOLLOWS}"'
)


# The stored ids of the Task the parameters `name` name, by its key or its UUID.
def _named(name: str) -> str:
    return f'SELECT "{_UUID}" FROM {_TASKS} WHERE "{_KEY}" = :{name}k OR "{_UUID}" = :{name}u'


# Both sides of the union, each keeping what `groups` name, and the parameters they bind. `done` is null for a `FOLLOWS`
# row, so no `done` term keeps one.
def _union(groups: Sequence[Sequence[Term]]) -> tuple[str, dict[str, Any]]:
    waits, follows, params = [], [f't."{_FOLLOWS}" IS NOT NULL'], {}
    for g, group in enumerate(groups):
        waiting, following = [], []
        for n, (field, _, value) in enumerate(group):
            name = f"p{g}_{n}"
            if field == "done":
                params[name] = value
                waiting.append(f'd."met" = :{name}')
                following.append("0")
                continue
            params |= {f"{name}k": value.upper(), f"{name}u": value.lower()}
            if field == "taskId":
                waiting.append(f'd."task_id" IN ({_named(name)})')
                following.append(f't."{_UUID}" IN ({_named(name)})')
            else:
                waiting.append(f'd."depends_on_task_id" IN ({_named(name)})')
                keys = f'SELECT "{_KEY}" FROM {_TASKS} WHERE "{_UUID}" IN ({_named(name)})'
                following.append(f't."{_FOLLOWS}" IN ({keys})')
        waits.append(f"({' OR '.join(waiting)})")
        follows.append(f"({' OR '.join(following)})")
    waited = f" WHERE {' AND '.join(waits)}" if waits else ""
    return f"({_WAITS}{waited} UNION ALL {_FOLLOWED} WHERE {' AND '.join(follows)})", params


def page(
    groups: Sequence[Sequence[Term]], after: tuple[str, int, str, str] | None, limit: int
) -> tuple[str, dict[str, Any]]:
    """At most `limit` relations `groups` keep that follow the place `after`, a task key, wait number, related key and
    type: the SQL and its parameters. Each row's `n` is that number, below every wait's for a `FOLLOWS`."""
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
