"""A Task's criterion rows and the waits linked to them: a criterion keeps its row, so its `id`, whatever number it takes."""

import json
from collections import defaultdict
from uuid import uuid7

from sqlalchemy import Connection

from starpulse.contracts.values.task_values import ProofKind
from starpulse.event_log.readmodel.tables import criteria
from starpulse.event_log.readmodel.upsert import upsert_changed

_FIELDS = ("kind", "n", "text", "checked", "evidence", "proof", "machine", "event")
#: What a row holds that its item leaves out: an item of a list no write gave a proof is a word one.
_DEFAULTS = {"proof": ProofKind.WORD, "machine": "", "event": ""}
#: An insert that, on a row holding its number, updates only what differs.
_SAVE = upsert_changed(criteria, ("task_id", "kind", "n"), _FIELDS[2:])
_HELD = "SELECT task_id, id, kind, n FROM task_criteria WHERE task_id IN (SELECT value FROM json_each(:tasks))"
#: A Task whose wait names a criterion that went or took another number reads as changed: its version moves, so no write
#: over the old read lands and no kept row serves it, and its position, so the feed draws it again.
_TOUCH = (
    "UPDATE tasks SET version = version + 1, seq = (SELECT max(seq) FROM tasks) + 1 WHERE id IN "
    "(SELECT d.task_id FROM task_wait_criteria w JOIN task_waits d ON d.id = w.task_wait_id "
    "WHERE w.task_criterion_id IN (SELECT value FROM json_each(:criteria)))"
)
#: A removed criterion takes every wait of its dependency with it: the Task then waits on the whole of it.
_DROP_WAITS = (
    "DELETE FROM task_wait_criteria WHERE task_wait_id IN (SELECT task_wait_id FROM task_wait_criteria "
    "WHERE task_criterion_id IN (SELECT value FROM json_each(:criteria)))"
)
_DROP = "DELETE FROM task_criteria WHERE id IN (SELECT value FROM json_each(:criteria))"
#: Moved rows go out of the way first, as two may swap numbers.
_ASIDE = "UPDATE task_criteria SET n = -n WHERE id IN (SELECT value FROM json_each(:criteria))"
_RENUMBER = "UPDATE task_criteria SET n = :n WHERE id = :id"
_UNLINK = "DELETE FROM task_wait_criteria WHERE task_wait_id IN (SELECT id FROM task_waits WHERE task_id = :task)"
_LINK = (
    "INSERT INTO task_wait_criteria (id, task_wait_id, task_criterion_id) "
    "SELECT :id, d.id, c.id FROM task_waits d JOIN task_criteria c "
    "ON c.task_id = d.depends_on_task_id AND c.kind = 'ac' AND c.n = :n "
    "WHERE d.task_id = :task AND d.depends_on_task_id = :target "
    "ON CONFLICT (task_wait_id, task_criterion_id) DO NOTHING"
)


def save_criteria(db: Connection, listed: list[tuple[str, list[dict]]], held: set[str]) -> None:
    """Make each Task's criteria rows the ones its list holds. An item continues the row numbered `was`, its own `n` when
    it has no `was` and none when `was` is None; a row no item continues is removed. `held` names the Tasks stored before."""
    stored: dict[str, list[tuple[str, str, int]]] = defaultdict(list)
    if held:
        for task, row, kind, n in db.exec_driver_sql(_HELD, {"tasks": json.dumps(sorted(held))}):
            stored[task].append((row, kind, n))
    lost: list[str] = []
    moved: list[dict] = []
    for task, items in listed:
        numbers = {(item["kind"], item.get("was", item["n"])): item["n"] for item in items}
        for row, kind, n in stored.get(task, ()):
            if (now := numbers.get((kind, n))) is None:
                lost.append(row)
            elif now != n:
                moved.append({"id": row, "n": now})
    if changed := lost + [each["id"] for each in moved]:
        db.exec_driver_sql(_TOUCH, {"criteria": json.dumps(changed)})
    if lost:
        db.exec_driver_sql(_DROP_WAITS, {"criteria": json.dumps(lost)})
        db.exec_driver_sql(_DROP, {"criteria": json.dumps(lost)})
    if moved:
        db.exec_driver_sql(_ASIDE, {"criteria": json.dumps([each["id"] for each in moved])})
        db.exec_driver_sql(_RENUMBER, moved)
    if rows := [
        {"task_id": task} | {field: {**_DEFAULTS, **item}[field] for field in _FIELDS}
        for task, items in listed
        for item in items
    ]:
        db.execute(_SAVE, rows)


def save_waits(db: Connection, listed: list[tuple[str, list[tuple[str, int]]]], held: set[str]) -> None:
    """Link each Task's dependency to the criteria it waits for, each a `(target id, number)`, and no others. A need
    naming no criterion of a dependency links nothing. `held` names the Tasks stored before: a new one holds no link."""
    for task, needs in listed:
        if task in held:
            db.exec_driver_sql(_UNLINK, {"task": task})
        for target, n in needs:
            db.exec_driver_sql(_LINK, {"id": str(uuid7()), "task": task, "target": target, "n": n})
