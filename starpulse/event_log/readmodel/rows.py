"""A Task row as the tables hold it: `fold`'s row in, the same row out, with the criteria in their own table."""

from collections.abc import Iterable

from sqlalchemy import Connection, and_, bindparam, delete, func, insert, or_, select, update
from sqlalchemy.dialects import sqlite

from starpulse.event_log.readmodel import task_uuid
from starpulse.event_log.readmodel.card_fields import STORED
from starpulse.event_log.readmodel.fold import Row
from starpulse.event_log.readmodel.tables import board_keys, criteria, machine_tasks, tasks


#: Built once, so a read pays neither building the statement nor its cache key, which cost more than running it.
_TASK = select(tasks).where(or_(tasks.c.id == bindparam("id"), tasks.c.uuid == bindparam("id")))
_IN_ORDER = (criteria.c.kind, criteria.c.n)
_CRITERIA = select(criteria).where(criteria.c.task_id == bindparam("id")).order_by(*_IN_ORDER)
#: A renamed task's criteria follow its UUID; a criterion of another UUID is not told by the key it once held.
_UUID_CRITERIA = (
    select(criteria)
    .where(or_(and_(criteria.c.task_id == bindparam("id"), criteria.c.task_uuid.is_(None)), criteria.c.task_uuid == bindparam("uuid")))
    .order_by(*_IN_ORDER)
)


def load(db: Connection, task_id: str) -> Row | None:
    """The Task's row, or None when it has none."""
    return load_at(db, task_id)[0]


def load_any_case(db: Connection, task_id: str) -> Row | None:
    """The Task's row under the id that spells `task_id` in any case, or None when it has none."""
    spelled = db.execute(select(tasks.c.id).where(func.lower(tasks.c.id) == task_id.lower())).scalar()
    return None if spelled is None else load(db, spelled)


def load_at(db: Connection, task_id: str) -> tuple[Row | None, int]:
    """The Task's row and the position of the last Event folded into it, or (None, 0) when it has no row."""
    found = db.execute(_TASK, {"id": task_id}).mappings().first()
    if found is None:
        return None, 0
    items = db.execute(_UUID_CRITERIA if found["uuid"] else _CRITERIA, {"id": task_id, "uuid": found["uuid"]}).mappings()
    row = {key: value for key, value in found.items() if key not in ("seq", "uuid", *STORED)} | {
        "criteria": [{key: value for key, value in item.items() if key not in ("task_id", "task_uuid")} for item in items]
    }
    return row, found["seq"]


def after(db: Connection, seq: int, limit: int) -> list[tuple[Row, int]]:
    """Up to `limit` rows folded past stream position `seq`, oldest first, each with the position it was folded to."""
    found = db.execute(select(tasks.c.id, tasks.c.seq).where(tasks.c.seq > seq).order_by(tasks.c.seq).limit(limit))
    return [(row, position) for task_id, position in found.all() if (row := load(db, task_id)) is not None]


def save_all(db: Connection, folded: Iterable[tuple[Row, int]]) -> None:
    """Replace each Task's row and criteria with its row, folded up to its stream position: one statement per table."""
    items = list(folded)
    if not items:
        return
    values = [
        {key: value for key, value in row.items() if key != "criteria"} | {"seq": seq, "uuid": _uuid(row)} for row, seq in items
    ]
    moved = [{"key": row["id"], "uuid": uuid} for row, _ in items if (uuid := _uuid(row)) != row["id"]]
    if moved:  # a row folded under the key before its Task gave a UUID is replaced by the row under that UUID
        old = select(tasks.c.uuid).where(tasks.c.id == bindparam("key"), tasks.c.uuid != bindparam("uuid"))
        db.execute(delete(criteria).where(criteria.c.task_uuid.in_(old)), moved)
        db.execute(delete(tasks).where(tasks.c.id == bindparam("key"), tasks.c.uuid != bindparam("uuid")), moved)
    upsert = sqlite.insert(tasks)
    db.execute(
        upsert.on_conflict_do_update(index_elements=["uuid"], set_={key: upsert.excluded[key] for key in values[0] if key != "uuid"}),
        values,
    )
    db.execute(delete(criteria).where(criteria.c.task_uuid == bindparam("task")), [{"task": _uuid(row)} for row, _ in items])
    if numbered := [{"task_uuid": _uuid(row), "task_id": row["id"]} | item for row, _ in items for item in row["criteria"]]:
        db.execute(insert(criteria), numbered)
    named = {name for row, _ in items for name in (row["id"], _uuid(row))}
    db.execute(delete(board_keys).where(board_keys.c.task_id == bindparam("task")), [{"task": name} for name in named])
    names = [
        {"token": token, "task_id": row["id"], "kind": kind}
        for row, _ in items
        for kind, tokens in (("uuid", [row["meta"].get("uuid")]), ("alias", row["meta"].get("aliases") or []))
        for token in tokens
        if token
    ]
    if names:
        keys = sqlite.insert(board_keys)
        db.execute(keys.on_conflict_do_update(index_elements=["token"], set_={"task_id": keys.excluded.task_id, "kind": keys.excluded.kind}), names)
    task_uuid.fill(db, [row["id"] for row, _ in items])
    if moved:
        db.execute(  # a machine row placed before its Task folded holds the key until the Task gives its UUID
            update(machine_tasks).where(machine_tasks.c.task == bindparam("key"), machine_tasks.c.task_uuid == bindparam("key")).values(task_uuid=bindparam("uuid")),
            moved,
        )


def _uuid(row: Row) -> str:
    return (row["meta"] or {}).get("uuid") or row["id"]
