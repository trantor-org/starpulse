"""Gives each Task back the criteria its History records and its rows lost, with their check marks: the data migration
of revision a7c3e9f5b2d1 runs it on a store that never restored them.

Revision 0113 rebuilt `tasks` with foreign keys on, so dropping the old table cascaded into
`task_criteria`. History kept every criterion. A Task given criteria again since then holds only those,
numbered from 1, so a plain refold would list them twice.
"""

from collections import defaultdict

from sqlalchemy import Connection, delete, insert, select

from starpulse.event_log.readmodel.fold import BrokenHistory, apply, replay
from starpulse.event_log.readmodel.tables import criteria, tasks
from starpulse.event_log.store import StoredEvent
from starpulse.event_log.tables import stream_events

__all__ = ["restore"]

_LISTED = (criteria.c.kind, criteria.c.n, criteria.c.text, criteria.c.checked, criteria.c.evidence)
_STORED = tuple(name for name in StoredEvent.__dataclass_fields__ if name != "position")


def restore(db: Connection) -> int:
    """Give each Task that lost criteria the ones its History records, in its rows, in the transaction `db` holds; the
    number of Tasks restored. A Task whose rows no loss explains is left as it is, so a second run changes nothing.

    It reads and writes only what the schema holds at that revision: the stream and `task_criteria`."""
    history: dict[str, list[StoredEvent]] = defaultdict(list)
    query = (
        select(stream_events)
        .where(stream_events.c.subject_kind == "task", stream_events.c.subject_id.in_(select(tasks.c.uuid)))
        .order_by(stream_events.c.version)
    )
    for row in db.execute(query).mappings():
        history[row["subject_id"]].append(StoredEvent(position=row["id"], **{name: row[name] for name in _STORED}))
    return sum(_restore(db, uuid, events) for uuid, events in history.items())


def _restore(db: Connection, uuid: str, events: list[StoredEvent]) -> bool:
    query = select(*_LISTED).where(criteria.c.task_id == uuid).order_by(criteria.c.kind, criteria.c.n)
    given = _given_back(events, [dict(each) for each in db.execute(query).mappings()])
    if given is None:
        return False
    db.execute(delete(criteria).where(criteria.c.task_id == uuid))
    db.execute(insert(criteria), [{"task_id": uuid} | each for each in given])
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
