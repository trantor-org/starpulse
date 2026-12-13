"""Gives each Task back the criteria its History records and its rows lost, with their check marks: the data migration
of revision a7c3e9f5b2d1 runs it on a store that never restored them.

Revision 0113 rebuilt `tasks` with foreign keys on, so dropping the old table cascaded into
`task_criteria`. History kept every criterion. A Task given criteria again since then holds only those,
numbered from 1, so a plain refold would list them twice.
"""

from sqlalchemy import Connection, inspect, select

from starpulse.event_log.readmodel import rows
from starpulse.event_log.readmodel.fold import BrokenHistory, Row, apply, fold_into, replay
from starpulse.event_log.readmodel.tables import tasks
from starpulse.event_log.store import EventStore, NewEvent, StoredEvent
from starpulse.event_log.store.event_store import MIGRATION

__all__ = ["restore"]


def restore(db: Connection) -> int:
    """Give each Task that lost criteria the ones its History records, in its rows, in the transaction `db` holds; the
    number of Tasks restored. A Task whose rows no loss explains is left as it is, so a second run changes nothing."""
    store = EventStore(db.engine)
    stored = {column["name"] for column in inspect(db).get_columns(tasks.name)}
    # a later revision adds these, so the save must not name them
    later = {column.key for column in tasks.columns if column.name not in stored}
    return sum(_restore(db, store, uuid, later) for uuid in list(db.execute(select(tasks.c.uuid)).scalars()))


def _restore(db: Connection, store: EventStore, uuid: str, later: set[str]) -> bool:
    events = store.read_in(db, "task", uuid)
    if not events:
        return False
    held: dict[str, tuple[Row | None, int]] = {}
    listed = fold_into(events, held, lambda task: rows.load_at(db, task, with_comments=False))  # any not folded yet
    [(stream, (row, position))] = held.items()
    assert row is not None  # the Events folded into it made it
    current = row["criteria"]
    given = _given_back(events, current)
    if given is None:
        return False
    if current:  # History lists the ones added again a second time, so it records the list the Task now holds
        edit = NewEvent("FieldsEdited", {"changes": {"criteria": [*given]}}, MIGRATION, MIGRATION)
        [stored] = store.append("task", stream, row["version"], [edit], connection=db, legacy=row["legacy"], fold=False)
        apply(row, stored)
        position = stored.position
    row["criteria"] = given
    kept = {key: value for key, value in row.items() if key not in later}
    rows.save_all(db, {stream: (kept, position)}, replaced=listed)
    return True


def _given_back(events: list[StoredEvent], current: list[dict]) -> list[dict] | None:
    """The criteria a Task whose rows list `current` should list, or None when no loss explains them: rows a loss left
    differ from the whole History and are what the Events since it fold into from none."""
    added = [index for index, event in enumerate(events) if event.type == "CriterionAdded"]
    if current == replay(events, strict=False)["criteria"] or len(current) > len(added):
        return None
    since = added[-len(current)] if current else len(events)
    row = replay(events[:since], strict=False)
    lost, row["criteria"] = row["criteria"], []
    try:
        for event in events[since:]:
            apply(row, event, strict=False)
    except BrokenHistory:  # a later Event names a criterion only the whole History holds
        return None
    if row["criteria"] != current:
        return None
    unmatched = list(lost)
    for criterion in current:
        same = next(
            (each for each in unmatched if (each["kind"], each["text"]) == (criterion["kind"], criterion["text"])), None
        )
        if same is None:
            number = 1 + sum(each["kind"] == criterion["kind"] for each in lost)
            lost.append(criterion | {"n": number})
            continue
        unmatched.remove(same)
        if criterion["checked"]:
            same.update(checked=True, evidence=criterion["evidence"])
    return sorted(lost, key=lambda each: (each["kind"], each["n"]))
