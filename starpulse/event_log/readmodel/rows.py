"""A Task row as the tables hold it: `fold`'s row in, the same row out, with the criteria and comments in their own tables."""

from collections.abc import Collection, Mapping

from sqlalchemy import Connection, bindparam, delete, func, insert, or_, select, update
from sqlalchemy.dialects import sqlite

from starpulse.event_log.readmodel import task_uuid
from starpulse.event_log.readmodel.card_fields import STORED
from starpulse.event_log.readmodel.fold import Row
from starpulse.event_log.readmodel.tables import board_keys, comments, criteria, machine_tasks, tasks
from starpulse.event_log.store.event_store import UUID


#: Built once, so a read pays neither building the statement nor its cache key, which cost more than running it.
#: The frozen `comments` column is never read: a Task's comments come from their own table.
_TASK = select(*(column for column in tasks.c if column.name != "comments")).where(or_(tasks.c.id == bindparam("id"), tasks.c.uuid == bindparam("id")))
#: A task's criteria are keyed by its UUID, so a renamed task's follow it; the UUID leads the primary key, so the read
#: never scans the table.
_CRITERIA = select(criteria).where(criteria.c.task_uuid == bindparam("uuid")).order_by(criteria.c.kind, criteria.c.n)
_COMMENTS = (
    select(comments.c.at, comments.c.actor, comments.c.text, comments.c.created)
    .where(comments.c.task_uuid == bindparam("uuid"))
    .order_by(comments.c.n)
)
_LAST_COMMENT = select(func.max(comments.c.n)).where(comments.c.task_uuid == bindparam("uuid"))
#: Columns a row is never saved from: the derived ones, and the comment list, frozen since its comments moved to their table.
_UNSAVED = ("seq", "uuid", *STORED)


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
    found = db.execute(_TASK, {"id": task_id}).mappings().first()
    if found is None:
        return None, 0
    items = db.execute(_CRITERIA, {"uuid": found["uuid"]}).mappings()
    notes = db.execute(_COMMENTS, {"uuid": found["uuid"]}).mappings() if with_comments else []
    row = {key: value for key, value in found.items() if key not in _UNSAVED} | {
        "criteria": [{key: value for key, value in item.items() if key not in ("task_id", "task_uuid")} for item in items],
        "comments": [{key: value for key, value in note.items() if value is not None} for note in notes],
    }
    return row, found["seq"]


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
    values = [{key: value for key, value in row.items() if key not in ("criteria", "comments")} | {"seq": seq, "uuid": uuid} for row, seq, uuid in items]
    moved = [{"key": row["id"], "uuid": uuid} for row, _, uuid in items if uuid != row["id"]]
    if moved:  # a row folded under the key before its Task gave a UUID is replaced by the row under that UUID
        old = select(tasks.c.uuid).where(tasks.c.id == bindparam("key"), tasks.c.uuid != bindparam("uuid"))
        db.execute(delete(criteria).where(criteria.c.task_uuid.in_(old)), moved)
        if kept := [names for names in moved if names["uuid"] not in replacing]:
            db.execute(update(comments).values(task_uuid=bindparam("uuid")).where(comments.c.task_uuid.in_(old)), kept)
        db.execute(delete(comments).where(comments.c.task_uuid.in_(old)), moved)
        db.execute(delete(tasks).where(tasks.c.id == bindparam("key"), tasks.c.uuid != bindparam("uuid")), moved)
    upsert = sqlite.insert(tasks)
    db.execute(
        upsert.on_conflict_do_update(index_elements=["uuid"], set_={key: upsert.excluded[key] for key in values[0] if key != "uuid"}),
        [value | {"comments": []} for value in values],
    )
    db.execute(delete(criteria).where(criteria.c.task_uuid == bindparam("task")), [{"task": uuid} for _, _, uuid in items])
    if numbered := [{"task_uuid": uuid, "task_id": row["id"]} | item for row, _, uuid in items for item in row["criteria"]]:
        db.execute(insert(criteria), numbered)
    if replacing:
        db.execute(delete(comments).where(comments.c.task_uuid == bindparam("task")), [{"task": uuid} for uuid in replacing])
    _add_comments(db, [(uuid, row["comments"]) for row, _, uuid in items if row["comments"]])
    named = {name for row, _, uuid in items for name in (row["id"], uuid)}
    db.execute(delete(board_keys).where(board_keys.c.task_id == bindparam("task")), [{"task": name} for name in named])
    names = [
        {"token": token, "task_id": row["id"], "kind": kind}
        for row, _, _ in items
        for kind, tokens in (("uuid", [row["meta"].get("uuid")]), ("alias", row["meta"].get("aliases") or []))
        for token in tokens
        if token
    ]
    if names:
        keys = sqlite.insert(board_keys)
        db.execute(keys.on_conflict_do_update(index_elements=["token"], set_={"task_id": keys.excluded.task_id, "kind": keys.excluded.kind}), names)
    task_uuid.fill(db, [row["id"] for row, _, _ in items])
    if moved:
        db.execute(  # a machine row placed before its Task folded holds the key until the Task gives its UUID
            update(machine_tasks).where(machine_tasks.c.task == bindparam("key"), machine_tasks.c.task_uuid == bindparam("key")).values(task_uuid=bindparam("uuid")),
            moved,
        )


def _add_comments(db: Connection, listed: list[tuple[str, list[dict]]]) -> None:
    """Store each Task's listed comments, numbered after the ones it holds."""
    added = []
    for uuid, notes in listed:
        last = db.execute(_LAST_COMMENT, {"uuid": uuid}).scalar() or 0
        added += [{"task_uuid": uuid, "n": last + n, "created": None} | note for n, note in enumerate(notes, 1)]
    if added:
        db.execute(insert(comments), added)


def _uuid(row: Row, stream: str) -> str:
    # A stream stored under a UUID is the Task's, stamped or not yet; a stream stored under its key holds the stamp.
    return stream if UUID.fullmatch(stream) else (row["meta"] or {}).get("uuid") or stream
