"""The `task_relations` rows of the Tasks a fold saves. A folded row names the Task it follows (`follows`) and the one
that caused it (`caused_by`) by UUID; an older Event named them by key or alias, and a cause by pull request too."""

import json
import logging
import re
from collections.abc import Callable, Collection, Mapping
from typing import Any
from uuid import uuid7

from sqlalchemy import Connection

from starpulse.event_log.readmodel.tables import task_relations, tasks
from starpulse.event_log.schema.tables import task_links

log = logging.getLogger(__name__)

#: The relation type of each row field that names a related Task.
KINDS = {"follows": "FOLLOWS", "caused_by": "CAUSED_BY"}


def related(field: str, task_id: str = f'"{tasks.name}"."id"') -> str:
    """The SQL of the UUID of the Task the Task `task_id` relates to as its row field `field` names it."""
    return (
        f'(SELECT "related_task_id" FROM "{task_relations.name}" WHERE "task_id" = {task_id}'
        f" AND \"type\" = '{KINDS[field]}')"
    )


_PULL = re.compile(r"(?P<repo>[\w.-]+/[\w.-]+)#(?P<number>\d+)")
_DELIVERER = f'SELECT "task_id" FROM "{task_links.name}" WHERE "role" = \'delivers\' AND "ref" = :ref'
_HELD = f'SELECT "id" FROM "{tasks.name}" WHERE "id" IN (SELECT value FROM json_each(:values))'
#: The types these rows are: every other `task_relations` row is another writer's.
_OWN = ", ".join(f"'{kind}'" for kind in KINDS.values())
_DROP = (
    f'DELETE FROM "{task_relations.name}" WHERE "task_id" IN (SELECT value FROM json_each(:tasks))'
    f' AND "type" IN ({_OWN})'
    ' AND json_array("task_id", "type", "related_task_id") NOT IN (SELECT value FROM json_each(:kept))'
)
_ADD = (
    f'INSERT INTO "{task_relations.name}" ("id", "task_id", "related_task_id", "type")'
    " VALUES (:id, :task_id, :related_task_id, :type)"
    ' ON CONFLICT ("task_id", "related_task_id", "type") DO NOTHING'
)
_DESCRIBE = (
    f'UPDATE "{tasks.name}" SET "description" = ltrim("description" || :line, char(10))'
    ' WHERE "id" = :task AND instr("description", :cause) = 0'
)


def save(
    db: Connection,
    listed: Collection[tuple[str, Mapping[str, Any]]],
    named: Callable[[Connection, set[str]], Mapping[str, str]],
) -> None:
    """Make each (UUID, row) of `listed` hold the relations its row names, writing only the ones that differ. `named`
    finds a Task by its lower-cased key or alias. A value that finds no other Task relates to none, and a cause is then
    added to the Task's description."""
    wanted = [(uuid, field, value) for uuid, row in listed for field in KINDS if (value := row.get(field))]
    held = {found for (found,) in db.exec_driver_sql(_HELD, {"values": json.dumps([v for _, _, v in wanted])})}
    spelled = named(db, {value.lower() for _, _, value in wanted if value not in held})
    rows = []
    for uuid, field, value in wanted:
        target = value if value in held else spelled.get(value.lower())
        if target is None and field == "caused_by" and (pull := _PULL.fullmatch(value)):
            ref = f"change:github:{pull['repo']}:{pull['number']}"
            target = db.exec_driver_sql(_DELIVERER, {"ref": ref}).scalar()
        if target and target != uuid:
            rows.append({"id": str(uuid7()), "task_id": uuid, "related_task_id": target, "type": KINDS[field]})
            continue
        log.warning("Task %s names %s, which no other Task answers to: it folds without that relation", uuid, value)
        if field == "caused_by":
            line = f"Caused by: {value}"
            db.exec_driver_sql(_DESCRIBE, {"task": uuid, "line": f"\n\n{line}", "cause": line})
    kept = [json.dumps([r["task_id"], r["type"], r["related_task_id"]], separators=(",", ":")) for r in rows]
    db.exec_driver_sql(_DROP, {"tasks": json.dumps([uuid for uuid, _ in listed]), "kept": json.dumps(kept)})
    if rows:
        db.exec_driver_sql(_ADD, rows)
