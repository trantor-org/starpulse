"""Gives each Task back the criteria its History records and its rows lost, with their check marks.

Revision 0113 rebuilt `starpulse_tasks` with foreign keys on, so dropping the old table cascaded into
`starpulse_task_criteria`. History kept every criterion. A Task given criteria again since then holds only those,
numbered from 1, so a plain refold would list them twice.
"""

import time

from sqlalchemy import Connection, Engine, select

from starpulse.event_log.readmodel import rows
from starpulse.event_log.readmodel.fold import BrokenHistory, Row, apply, fold_into, replay
from starpulse.event_log.readmodel.search_row import SearchIndex, index_row
from starpulse.event_log.readmodel.tables import tasks
from starpulse.event_log.store import EventStore, NewEvent, StoredEvent
from starpulse.event_log.store.event_store import MIGRATION
from starpulse.event_log.table_registry import is_stamped, stamp_of, write_stamp

__all__ = ["restore", "restored"]

#: The stamp that records the one restore a store owes, keyed by the revision that deleted the rows.
_FAMILY, _STAMP = "lost-criteria", stamp_of("0113")
#: Tasks read and written under one hold of the write lock, so a live writer waits for one batch, never the whole store.
_BATCH = 100
#: How long the lock stays free between batches: longer than SQLite's longest busy-retry sleep, so a waiting writer
#: takes it.
_YIELD = 0.2


def restored(engine: Engine) -> bool:
    """Whether `restore` has run on the store."""
    with engine.connect() as db:
        return is_stamped(db, _FAMILY, _STAMP)


def restore(engine: Engine, search: SearchIndex | None) -> int:
    """Once per store, give each Task that lost criteria the ones its History records, in its rows and in `search`;
    the number of Tasks restored."""
    if restored(engine):
        return 0
    store = EventStore(engine)
    with engine.connect() as db:
        uuids = list(db.execute(select(tasks.c.uuid)).scalars())
    given = 0
    for start in range(0, len(uuids), _BATCH):
        if start:
            time.sleep(_YIELD)
        with engine.begin() as db:
            db.exec_driver_sql("BEGIN IMMEDIATE")  # no Event lands between a Task's read and its write
            given += sum(_restore(db, store, uuid, search) for uuid in uuids[start : start + _BATCH])
    with engine.begin() as db:
        write_stamp(db, _FAMILY, _STAMP)
    return given


def _restore(db: Connection, store: EventStore, uuid: str, search: SearchIndex | None) -> bool:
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
        [stored] = store.append("task", stream, row["version"], [edit], connection=db, legacy=row["legacy"])
        apply(row, stored)
        position = stored.position
    row["criteria"] = given
    rows.save_all(db, {stream: (row, position)}, replaced=listed)
    if search is not None and (full := rows.load(db, row["id"])) is not None:
        index_row(search, db, full)  # its `seq` may not move, so the search checkpoint would skip it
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
