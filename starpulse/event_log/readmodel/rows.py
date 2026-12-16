"""A Task row as the tables hold it: `fold`'s row in, the same row out, with the criteria, comments and dependencies in their own tables."""

import json
import logging
import re
from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping
from functools import cache
from typing import Any

from sqlalchemy import Connection, bindparam, delete, func, insert, or_, select, update
from sqlalchemy.dialects import sqlite
from sqlalchemy.sql import Insert

from starpulse.event_log import fixed_sql
from starpulse.event_log.readmodel import task_uuid
from starpulse.event_log.readmodel.card_fields import STORED
from starpulse.event_log.readmodel.fold import Row
from starpulse.event_log.readmodel.queries import dependency_keys
from starpulse.event_log.readmodel.tables import comments, criteria, dependencies, tasks
from starpulse.event_log.store.board_tables import TASK_MACHINE, machine_states, machines
from starpulse.event_log.store.event_store import UUID
from starpulse.event_log.tables import milestones
from starpulse.event_log.tables import stored as stored_time

log = logging.getLogger(__name__)


#: A key or alias that ends in a number of at most 15 digits, as `task_counters` counts them.
_NUMBERED = re.compile(r"(.+)-(\d{1,15})")
_NEXT_NUMBER = (
    "INSERT INTO task_counters (prefix, last_number) VALUES (:prefix, 1) "
    "ON CONFLICT (prefix) DO UPDATE SET last_number = last_number + 1 RETURNING last_number"
)
_RAISE = (
    "INSERT INTO task_counters (prefix, last_number) VALUES (:prefix, :last) "
    "ON CONFLICT (prefix) DO UPDATE SET last_number = max(last_number, excluded.last_number)"
)
_ID = f'"{tasks.name}"."id"'
#: Fixed SQL, so a cold worker's read builds and compiles no statement (`fixed_sql`). The frozen `comments` column is
#: never read: a Task's comments come from their own table. A milestone is stored as an id and read as the key the Task
#: model holds, empty when the Task names none; its dependencies as the JSON list of their keys.
_HOLDS = f'EXISTS (SELECT 1 FROM "{machine_states.name}" WHERE "id" = "{tasks.name}"."state_id" AND "role" = \'{{}}\')'
#: Whether the Task is archived, as `fold` derives it: it holds a final state, or, on a Board that declares none, it has an
#: archive time and is not Done.
ARCHIVED_SQL = (
    f'({_HOLDS.format("final")} OR ("{tasks.name}"."archived_at" IS NOT NULL AND NOT {_HOLDS.format("done")}'
    f' AND NOT EXISTS (SELECT 1 FROM "{machine_states.name}" AS s JOIN "{machines.name}" AS m ON m."id" = s."machine_id"'
    f" WHERE m.\"name\" = '{TASK_MACHINE}' AND s.\"role\" = 'final')))"
)
_COLUMNS = (
    f'{fixed_sql.columns(tasks, "comments", "milestone_id")}, coalesce((SELECT "key" FROM "{milestones.name}"'
    f' WHERE "id" = "{tasks.name}"."milestone_id"), \'\') AS "milestone", '
    f'{dependency_keys(_ID)} AS "dependencies"'
    + "".join(
        f', (SELECT "key" FROM "{machine_states.name}" WHERE "id" = "{tasks.name}"."{column}_id") AS "{column}_key",'
        f' coalesce((SELECT "label" FROM "{machine_states.name}" WHERE "id" = "{tasks.name}"."{column}_id"), \'\') AS "{column}"'
        for column in ("state", "previous")
    )
    + f', {ARCHIVED_SQL} AS "archived"'
)
_TASK = f'SELECT {_COLUMNS} FROM "{tasks.name}" WHERE "key" = :id OR "id" = :id'
#: The three reads of many tasks at once, their keys bound as one JSON list, so no list is too long to bind.
_LISTED = "IN (SELECT value FROM json_each(:keys))"
_TASKS = f'SELECT {_COLUMNS} FROM "{tasks.name}" WHERE "key" {_LISTED}'
#: A task's criteria are keyed by its UUID, so a renamed task's follow it; the UUID leads their natural key, so the read
#: never scans the table. One Task's read compares its UUID, which sorts nothing that a bound list would.
_CRITERIA = (
    f'SELECT {fixed_sql.columns(criteria, "id")} FROM "{criteria.name}" WHERE "task_id" {{}} ORDER BY "kind", "n"'
)
_COMMENTS = (
    f'SELECT "task_id", "at", "actor", "text", "created" FROM "{comments.name}" WHERE "task_id" {{}} ORDER BY "n"'
)
_ONE, _MANY = ((_CRITERIA.format(keys), _COMMENTS.format(keys)) for keys in ("= :uuid", _LISTED))
_LAST_COMMENT = select(func.max(comments.c.n)).where(comments.c.task_id == bindparam("uuid"))
#: What a save runs, built once: building a statement costs more than running it, and a write pays it each time. A row
#: folded under the key before its Task gave a UUID is replaced by the row under that UUID.
_OLD = select(tasks.c.uuid).where(tasks.c.id == bindparam("key"), tasks.c.uuid != bindparam("uuid"))
_DROP_OLD_CRITERIA = delete(criteria).where(criteria.c.task_id.in_(_OLD))
_DROP_OLD_DEPENDENCIES = delete(dependencies).where(dependencies.c.task_id.in_(_OLD))
_KEEP_OLD_COMMENTS = update(comments).values(task_id=bindparam("uuid")).where(comments.c.task_id.in_(_OLD))
_DROP_OLD_COMMENTS = delete(comments).where(comments.c.task_id.in_(_OLD))
_STAMPED = f'SELECT "key", "id" FROM "{tasks.name}" WHERE "key" {_LISTED}'
_HELD = f'SELECT "id" FROM "{tasks.name}" WHERE "id" {_LISTED}'
_DROP_OLD_ROW = delete(tasks).where(tasks.c.id == bindparam("key"), tasks.c.uuid != bindparam("uuid"))
_DROP_CRITERIA = delete(criteria).where(criteria.c.task_id == bindparam("task"))
_DROP_COMMENTS = delete(comments).where(comments.c.task_id == bindparam("task"))
_DROP_DEPENDENCIES = delete(dependencies).where(dependencies.c.task_id == bindparam("task"))
#: The id of each Task whose key is one of the bound `keys` in any case, and of each one listing one as an alias, by the
#: name lower-cased: a dependency is written as a person typed it.
_BY_KEY = (
    f'SELECT lower("key"), "id" FROM "{tasks.name}" WHERE lower("key") IN (SELECT lower(value) FROM json_each(:keys))'
)
_BY_ALIAS = (
    f'SELECT lower(alias.value), "{tasks.name}"."id" FROM "{tasks.name}", json_each("aliases") AS alias WHERE "aliases" != \'[]\' '
    "AND lower(alias.value) IN (SELECT lower(value) FROM json_each(:keys))"
)
_MILESTONES = select(milestones.c.key, milestones.c.id).where(milestones.c.key.in_(bindparam("keys", expanding=True)))
_HEAD = f'SELECT "id", "version" FROM "{tasks.name}" WHERE "key" = :id OR "id" = :id'
_SWAP = f'UPDATE "{tasks.name}" SET "version" = :version WHERE "id" = :uuid AND "version" = :expected'
#: Where a task stands: what a write's reopen check reads, without its criteria, comments or other columns.
_PLACE = (
    f'SELECT {ARCHIVED_SQL} AS "archived", (SELECT "key" FROM "{machine_states.name}" WHERE "id" = "{tasks.name}"."state_id") AS "state_key",'
    f' (SELECT "key" FROM "{milestones.name}" WHERE "id" = "{tasks.name}"."milestone_id") AS "milestone"'
    f' FROM "{tasks.name}" WHERE "key" = :id OR "id" = :id'
)
#: Whether a Task takes a comment: its key, row, archived flag and lane, without the rest of the row.
_STANDING = (
    f'SELECT "key", "id", "version", {ARCHIVED_SQL} AS "archived", (SELECT "key" FROM "{machine_states.name}"'
    f' WHERE "id" = "{tasks.name}"."state_id") AS "state_key" FROM "{tasks.name}" WHERE "key" = :id OR "id" = :id'
)
#: A comment moves only when its Task last changed and the position its row is folded to.
_TOUCH = f'UPDATE "{tasks.name}" SET "updated_at" = :at, "seq" = :seq WHERE "id" = :uuid'
_NEWEST_SEQ = select(func.coalesce(func.max(tasks.c.seq), 0))
_INSERT_CRITERIA = insert(criteria)
_INSERT_COMMENTS = insert(comments)
_INSERT_DEPENDENCIES = insert(dependencies)
#: Columns a row is never saved from: the derived ones, and the comment list, frozen since its comments moved to their table.
_UNSAVED = ("seq", *STORED)


def load(db: Connection, task_id: str) -> Row | None:
    """The Task's row, or None when it has none."""
    return load_at(db, task_id)[0]


def head(db: Connection, task_id: str) -> tuple[str, int] | None:
    """The UUID and version of the row `task_id` names, as its key or its UUID, or None when no row is stored."""
    found = db.exec_driver_sql(_HEAD, {"id": task_id}).first()
    return None if found is None else (found[0], found[1])


def place(db: Connection, task_id: str) -> Mapping[str, Any] | None:
    """The `archived`, `state_key` and `milestone` of the row `task_id` names, or None when no row is stored."""
    return db.exec_driver_sql(_PLACE, {"id": task_id}).mappings().first()


def standing(db: Connection, task_id: str) -> Mapping[str, Any] | None:
    """The `key`, `id`, `version`, `archived` and `state_key` of the row `task_id` names, or None when none is stored."""
    return db.exec_driver_sql(_STANDING, {"id": task_id}).mappings().first()


def add_comments(db: Connection, uuid: str, notes: list[dict[str, Any]], at: float, seq: int) -> None:
    """Add `notes` to the comments of the row stored under `uuid`, last changed `at` and folded to `seq`, reading and
    writing nothing else of it."""
    _add_comments(db, [(uuid, notes)])
    db.exec_driver_sql(_TOUCH, {"at": stored_time(at), "seq": seq, "uuid": uuid})


def lane_request(db: Connection, task_id: str) -> dict[str, Any] | None:
    """The lane request the Task's row holds, `{kind, by, reason, lane?, version, at}`, or None."""
    return db.execute(select(tasks.c.lane_request).where(or_(tasks.c.id == task_id, tasks.c.uuid == task_id))).scalar()


def next_number(db: Connection, prefix: str) -> int:
    """The number a new `<prefix>-N` takes: the prefix's counter raised by one, in the caller's transaction."""
    return db.exec_driver_sql(_NEXT_NUMBER, {"prefix": prefix.lower()}).scalar_one()


def raise_counters(db: Connection, names: Iterable[str]) -> None:
    """Raise each prefix's counter to the highest `<prefix>-N` among `names`, in any case, and lower none; a name of any
    other shape counts for none."""
    highest: dict[str, int] = {}
    for name in names:
        if numbered := _NUMBERED.fullmatch(name):
            prefix = numbered[1].lower()
            highest[prefix] = max(highest.get(prefix, 0), int(numbered[2]))
    if highest:
        db.exec_driver_sql(_RAISE, [{"prefix": prefix, "last": number} for prefix, number in highest.items()])


def facts(db: Connection, ids: Collection[str], *names: str) -> dict[str, dict[str, Any]]:
    """The columns `names` of each Task `ids` name by key, by that key: a read of a few fields of many, with none of
    their criteria or comments."""
    found = db.execute(select(tasks.c.id, *(tasks.c[name] for name in names)).where(tasks.c.id.in_(list(ids))))
    return {task: dict(zip(names, values, strict=True)) for task, *values in found}


def filed(db: Connection, milestone: str, created_by: str) -> bool:
    """Whether a task `created_by` names is in the milestone keyed `milestone`, archived or not."""
    held = select(tasks.c.id).join(milestones, tasks.c.milestone_id == milestones.c.id)
    found = held.where(milestones.c.key == milestone, tasks.c.created_by == created_by).limit(1)
    return db.execute(found).first() is not None


def swap_version(db: Connection, uuid: str, expected: int, version: int) -> bool:
    """Move the row stored under `uuid` from version `expected` to `version`; false when it holds another version."""
    return db.exec_driver_sql(_SWAP, {"version": version, "uuid": uuid, "expected": expected}).rowcount == 1


def newest_seq(db: Connection) -> int:
    """The `seq` of the row written last, 0 for a store with no row: the position the next write's first Event follows."""
    return db.execute(_NEWEST_SEQ).scalar_one()


def load_any_case(db: Connection, task_id: str) -> Row | None:
    """The Task's row under the id that spells `task_id` in any case, or None when it has none."""
    spelled = db.execute(select(tasks.c.id).where(func.lower(tasks.c.id) == task_id.lower())).scalar()
    return None if spelled is None else load(db, spelled)


def load_at(db: Connection, task_id: str, *, with_comments: bool = True) -> tuple[Row | None, int]:
    """The Task's row and the position of the last Event folded into it, or (None, 0) when it has no row.

    Without `with_comments` the row lists no comments, so a fold onto it lists only the ones it adds, which `save_all`
    numbers after those stored: a write's read, which never reads a long comment list to add one."""
    found = db.exec_driver_sql(_TASK, {"id": task_id}).mappings().first()
    if found is None:
        return None, 0
    found = fixed_sql.decode(tasks, found)
    criteria_of, comments_of = _ONE
    items = db.exec_driver_sql(criteria_of, {"uuid": found["uuid"]}).mappings()
    notes = db.exec_driver_sql(comments_of, {"uuid": found["uuid"]}).mappings() if with_comments else []
    return _row(found, items, notes), found["seq"]


def load_many(db: Connection, ids: Collection[str]) -> dict[str, Row]:
    """`load` of each of `ids` some Task is stored under, spelled as stored, in three statements however many."""
    named = db.exec_driver_sql(_TASKS, {"keys": json.dumps(list(ids))}).mappings()
    found = [fixed_sql.decode(tasks, row) for row in named]
    if not found:
        return {}
    bound = {"keys": json.dumps([row["uuid"] for row in found])}
    items, notes = defaultdict(list), defaultdict(list)
    for held, sql in zip((items, notes), _MANY, strict=True):
        for item in db.exec_driver_sql(sql, bound).mappings():
            held[item["task_id"]].append(item)
    return {row["id"]: _row(row, items[row["uuid"]], notes[row["uuid"]]) for row in found}


def _row(found: Mapping[str, Any], items: Iterable[Mapping[str, Any]], notes: Iterable[Mapping[str, Any]]) -> Row:
    return {key: value for key, value in found.items() if key not in _UNSAVED} | {
        "uuid": found["uuid"] if UUID.fullmatch(found["uuid"]) else "",
        "dependencies": fixed_sql.loads(found["dependencies"]),
        "archived": bool(found["archived"]),
        "criteria": [
            {key: value for key, value in fixed_sql.decode(criteria, item).items() if key != "task_id"}
            for item in items
        ],
        "comments": [
            {
                key: value
                for key, value in fixed_sql.decode(comments, note).items()
                if value is not None and key != "task_id"
            }
            for note in notes
        ],
    }


def after(db: Connection, seq: int, limit: int) -> list[tuple[Row, int]]:
    """Up to `limit` rows folded past stream position `seq`, oldest first, each with the position it was folded to."""
    found = db.execute(select(tasks.c.id, tasks.c.seq).where(tasks.c.seq > seq).order_by(tasks.c.seq).limit(limit))
    return [(row, position) for task_id, position in found.all() if (row := load(db, task_id)) is not None]


def save_all(db: Connection, folded: Mapping[str, tuple[Row, int]], *, replaced: Collection[str] = ()) -> None:
    """Replace each Task's row and criteria with its row, folded from its stream up to its stream position, and add the
    comments it lists after those stored: one statement per table. The comments of a stream in `replaced` replace the
    stored ones instead: its row was folded from its first Event, or from an Event that set the whole list."""
    items = [(row, seq, _uuid(row, stream)) for stream, (row, seq) in folded.items()]
    if not items:
        return
    replacing = {_uuid(row, stream) for stream, (row, _) in folded.items() if stream in replaced}
    named = _milestone_ids(db, [row["milestone"] for row, _, _ in items])
    values = [
        {
            key: value
            for key, value in row.items()
            if key
            not in (
                "criteria",
                "comments",
                "dependencies",
                "milestone",
                "state",
                "previous",
                "state_key",
                "previous_key",
                "archived",
            )
        }
        | {"seq": seq, "uuid": uuid, "milestone_id": named.get(row["milestone"])}
        for row, seq, uuid in items
    ]
    stored = dict(db.exec_driver_sql(_STAMPED, {"keys": json.dumps([row["id"] for row, _, _ in items])}).all())
    held = {found for (found,) in db.exec_driver_sql(_HELD, {"keys": json.dumps([uuid for _, _, uuid in items])})}
    moved = [
        {"key": row["id"], "uuid": uuid}
        for row, _, uuid in items
        if uuid != row["id"] and stored.get(row["id"], uuid) != uuid  # a key no row holds has nothing to move
    ]
    if moved:  # a row folded under the key before its Task gave a UUID is replaced by the row under that UUID
        db.execute(_DROP_OLD_CRITERIA, moved)
        db.execute(_DROP_OLD_DEPENDENCIES, moved)
        if kept := [names for names in moved if names["uuid"] not in replacing]:
            db.execute(_KEEP_OLD_COMMENTS, kept)
        db.execute(_DROP_OLD_COMMENTS, moved)
        task_uuid.move(db, moved)  # before the old row goes: its deletion cascades to every row still held under its id
        db.execute(_DROP_OLD_ROW, moved)
    db.execute(_upsert(tuple(values[0])), [value | {"comments": []} for value in values])
    task_uuid.adopt(db, [{"key": row["id"], "uuid": uuid} for row, _, uuid in items if row["id"] not in stored])
    raise_counters(
        db, [name for row, _, _ in items for name in (*row["aliases"], *([] if row["id"] in stored else [row["id"]]))]
    )
    # a new row has no children to drop; a Task given a new key still holds its rows under its UUID
    stored_before = [uuid for row, _, uuid in items if row["id"] in stored or uuid in held]
    if stored_before:
        db.execute(_DROP_CRITERIA, [{"task": uuid} for uuid in stored_before])
    _save_dependencies(db, [(uuid, row["dependencies"]) for row, _, uuid in items], stored_before)
    if numbered := [{"task_id": uuid} | item for row, _, uuid in items for item in row["criteria"]]:
        db.execute(_INSERT_CRITERIA, numbered)
    if dropping := replacing.intersection(stored_before):
        db.execute(_DROP_COMMENTS, [{"task": uuid} for uuid in dropping])
    _add_comments(db, [(uuid, row["comments"]) for row, _, uuid in items if row["comments"]])


@cache
def _upsert(columns: tuple[str, ...]) -> Insert:
    """The statement that stores a Task row with `columns`, replacing the one its UUID names."""
    upsert = sqlite.insert(tasks)
    return upsert.on_conflict_do_update(
        index_elements=[tasks.c.uuid], set_={key: upsert.excluded[key] for key in columns if key != "uuid"}
    )


def _milestone_ids(db: Connection, keys: Collection[str]) -> dict[str, str]:
    """The id of each milestone `keys` name; a key no milestone has is left out, reported by that key, so its Task holds
    none."""
    wanted = {key for key in keys if key}
    if not wanted:
        return {}
    found = dict(db.execute(_MILESTONES, {"keys": list(wanted)}).all())
    for key in sorted(wanted - found.keys()):
        log.warning("a Task names milestone %s, which no milestone has: it folds to no milestone", key)
    return found


def _save_dependencies(db: Connection, listed: list[tuple[str, list[str]]], stored_before: list[str]) -> None:
    """Replace each Task's dependency rows with the Tasks its list names, each once, in order; `stored_before` names the
    ones that may hold rows to drop. A dependency naming no Task is reported and left out, as a milestone no row holds is."""
    if stored_before:
        db.execute(_DROP_DEPENDENCIES, [{"task": uuid} for uuid in stored_before])
    if not (named := {key.lower() for _, keys in listed for key in keys}):
        return
    found = dict(db.exec_driver_sql(_BY_KEY, {"keys": json.dumps(sorted(named))}).all())
    if lacking := named - found.keys():  # a key that is no Task's may be one's alias
        for name, task in db.exec_driver_sql(_BY_ALIAS, {"keys": json.dumps(sorted(lacking))}).all():
            found.setdefault(name, task)
    added = []
    for uuid, keys in listed:
        targets: dict[str, None] = {}
        for key in keys:
            if (target := found.get(key.lower())) is None:
                log.warning("Task %s waits on %s, which no Task has: it folds without that dependency", uuid, key)
            elif target != uuid:
                targets[target] = None
        added += [{"task_id": uuid, "depends_on_task_id": target, "n": n} for n, target in enumerate(targets)]
    if added:
        db.execute(_INSERT_DEPENDENCIES, added)


def _add_comments(db: Connection, listed: list[tuple[str, list[dict]]]) -> None:
    """Store each Task's listed comments, numbered after the ones it holds."""
    added = []
    for uuid, notes in listed:
        last = db.execute(_LAST_COMMENT, {"uuid": uuid}).scalar() or 0
        added += [{"task_id": uuid, "n": last + n, "created": None} | note for n, note in enumerate(notes, 1)]
    if added:
        db.execute(_INSERT_COMMENTS, added)


def _uuid(row: Row, stream: str) -> str:
    # A stream stored under a UUID is the Task's, stamped or not yet; a stream stored under its key holds the stamp.
    return stream if UUID.fullmatch(stream) else row["uuid"] or stream
