"""A Task row as the tables hold it: `fold`'s row in, the same row out, with the criteria and comments in their own tables."""

import json
import logging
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
from starpulse.event_log.readmodel.tables import board_keys, comments, criteria, tasks
from starpulse.event_log.store.board_tables import machine_states
from starpulse.event_log.store.event_store import UUID
from starpulse.event_log.tables import milestones

log = logging.getLogger(__name__)


#: Fixed SQL, so a cold worker's read builds and compiles no statement (`fixed_sql`). The frozen `comments` column is
#: never read: a Task's comments come from their own table. A milestone is stored as an id and read as the key the Task
#: model holds, empty when the Task names none.
_COLUMNS = (
    f'{fixed_sql.columns(tasks, "comments", "milestone_id")}, coalesce((SELECT "key" FROM "{milestones.name}"'
    f' WHERE "id" = "{tasks.name}"."milestone_id"), \'\') AS "milestone"'
    + "".join(
        f', (SELECT "key" FROM "{machine_states.name}" WHERE "id" = "{tasks.name}"."{column}_id") AS "{column}_key"'
        for column in ("state", "previous")
    )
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
_KEEP_OLD_COMMENTS = update(comments).values(task_id=bindparam("uuid")).where(comments.c.task_id.in_(_OLD))
_DROP_OLD_COMMENTS = delete(comments).where(comments.c.task_id.in_(_OLD))
_STAMPED = f'SELECT "key", "id" FROM "{tasks.name}" WHERE "key" {_LISTED}'
_DROP_OLD_ROW = delete(tasks).where(tasks.c.id == bindparam("key"), tasks.c.uuid != bindparam("uuid"))
_DROP_CRITERIA = delete(criteria).where(criteria.c.task_id == bindparam("task"))
_DROP_COMMENTS = delete(comments).where(comments.c.task_id == bindparam("task"))
_MILESTONES = select(milestones.c.key, milestones.c.id).where(milestones.c.key.in_(bindparam("keys", expanding=True)))
_KEPT = func.json_each(bindparam("keep")).table_valued("value")
_DROP_NAMES = delete(board_keys).where(
    or_(board_keys.c.task_id == bindparam("task"), board_keys.c.task_id == bindparam("key")),
    board_keys.c.token.not_in(select(_KEPT.c.value)),
)
_KEYS = sqlite.insert(board_keys)
_NAME = _KEYS.on_conflict_do_update(
    index_elements=["token"], set_={"task_id": _KEYS.excluded.task_id, "kind": _KEYS.excluded.kind}
)
_INSERT_CRITERIA = insert(criteria)
_INSERT_COMMENTS = insert(comments)
#: Columns a row is never saved from: the derived ones, and the comment list, frozen since its comments moved to their table.
_UNSAVED = ("seq", *STORED)


def load(db: Connection, task_id: str) -> Row | None:
    """The Task's row, or None when it has none."""
    return load_at(db, task_id)[0]


def load_any_case(db: Connection, task_id: str) -> Row | None:
    """The Task's row under the id that spells `task_id` in any case, or None when it has none."""
    spelled = db.execute(select(tasks.c.id).where(func.lower(tasks.c.id) == task_id.lower())).scalar()
    return None if spelled is None else load(db, spelled)


def load_at(db: Connection, task_id: str, *, with_comments: bool = True) -> tuple[Row | None, int]:
    """The Task's row and the position of the last Event folded into it, or (None, 0) when it has no row.

    Without `with_comments` the row lists no comments, so a fold onto it lists only the ones it adds, which `save_all`
    numbers after those stored: the projector's read, which never reads a long comment list to add one."""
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
            if key not in ("criteria", "comments", "milestone", "state_key", "previous_key")
        }
        | {"seq": seq, "uuid": uuid, "milestone_id": named.get(row["milestone"])}
        for row, seq, uuid in items
    ]
    stored = dict(db.exec_driver_sql(_STAMPED, {"keys": json.dumps([row["id"] for row, _, _ in items])}).all())
    moved = [
        {"key": row["id"], "uuid": uuid}
        for row, _, uuid in items
        if uuid != row["id"] and stored.get(row["id"]) != uuid
    ]
    if moved:  # a row folded under the key before its Task gave a UUID is replaced by the row under that UUID
        db.execute(_DROP_OLD_CRITERIA, moved)
        if kept := [names for names in moved if names["uuid"] not in replacing]:
            db.execute(_KEEP_OLD_COMMENTS, kept)
        db.execute(_DROP_OLD_COMMENTS, moved)
        db.execute(_DROP_OLD_ROW, moved)
    db.execute(_upsert(tuple(values[0])), [value | {"comments": []} for value in values])
    db.execute(_DROP_CRITERIA, [{"task": uuid} for _, _, uuid in items])
    if numbered := [{"task_id": uuid} | item for row, _, uuid in items for item in row["criteria"]]:
        db.execute(_INSERT_CRITERIA, numbered)
    if replacing:
        db.execute(_DROP_COMMENTS, [{"task": uuid} for uuid in replacing])
    _add_comments(db, [(uuid, row["comments"]) for row, _, uuid in items if row["comments"]])
    _name(db, items)
    task_uuid.move(db, moved)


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
    found = dict(db.execute(_MILESTONES, {"keys": list(wanted)}).all())
    for key in sorted(wanted - found.keys()):
        log.warning("a Task names milestone %s, which no milestone has: it folds to no milestone", key)
    return found


def _name(db: Connection, items: list[tuple[Row, int, str]]) -> None:
    """Keep in `board_keys` the names each Task answers to besides its key; a name it still has keeps its row's id."""
    names, dropped = [], []
    for row, _, uuid in items:
        held = [("uuid", row["uuid"]), *(("alias", alias) for alias in row["aliases"])]
        names += [{"token": token, "task_id": uuid, "kind": kind} for kind, token in held if token]
        dropped.append({"task": uuid, "key": row["id"], "keep": json.dumps([token for _, token in held])})
    db.execute(
        _DROP_NAMES, dropped
    )  # a row folded under the key before its Task gave a UUID named the Task by that key
    if names:
        db.execute(_NAME, names)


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
