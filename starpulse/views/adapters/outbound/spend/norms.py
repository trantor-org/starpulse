"""The reads of the stored spend norms: each finished task's weights per phase (`spend_weights`), each cell's medians
(`spend_norms`, `spend_step_medians`) and each task's record (`spend_records`, `spend_record_phases`), which `SpendNorm` keeps
(`KeepSpendNorm`), and what it takes to keep them. Each is one statement,
whatever it asks for, and answers one packed row where it may hold many."""

import json
from collections import defaultdict
from collections.abc import Collection
from datetime import UTC, datetime

from sqlalchemy import Engine, func, literal_column, or_, select

from starpulse.event_log.readmodel import hot_sql, task_uuid
from starpulse.event_log.readmodel.read_model import ReadModel
from starpulse.event_log.schema.tables import (
    machine_events,
    spend_record_phases,
    spend_records,
    spend_step_medians,
    spend_weights,
    stored,
)
from starpulse.history.model import spend

__all__ = [
    "appended",
    "newest_event",
    "norms_of",
    "peers_of",
    "phases_of",
    "read_since",
    "recorded_phases_of",
    "records_of",
    "step_medians_of",
    "to_start_from",
    "unrecorded",
    "weights_of",
]

Cell = tuple[str, int]


#: The stored cells asked for, as a `WHERE` of `spend_norms AS norm` joined to `json_each(:cells) AS asked`.
_ASKED = (
    "json_each(:cells) AS asked CROSS JOIN spend_norms AS norm ON norm.kind = json_extract(asked.value, '$[0]') "
    "AND norm.size = json_extract(asked.value, '$[1]') AND norm.finished_on >= :since"
)
_NORMS = (
    "SELECT json_group_array(json_array(norm.kind, norm.size, phase, profile, "
    f"{hot_sql.float_json('median')})) FROM {_ASKED}"
)
#: Each task in an asked cell's norm, by profile, its building profile standing for every one where it has one: the cell's tasks finished in the window before its newest.
_PEERS = (
    "SELECT json_group_array(json_array(held.kind, held.size, task.key, held.main, held.wte, held.steps)) "
    "FROM (SELECT peer.kind, peer.size, peer.task_id, coalesce(nullif(peer.built, ''), peer.profile) AS main, "
    "total(peer.wte) AS wte, sum(peer.steps) AS steps "
    f"FROM {_ASKED} AND norm.phase = '{spend.WHOLE}' AND norm.profile = '' "
    "CROSS JOIN spend_weights AS peer ON peer.kind = norm.kind AND peer.size = norm.size AND peer.finished_on >= "
    f"strftime('%Y-%m-%d %H:%M:%f', norm.finished_on, '-{int(spend.PEER_HOURS)} hours') "
    "GROUP BY peer.task_id, main) AS held CROSS JOIN tasks AS task ON task.id = held.task_id"
)


#: The finished tasks with stored weights or phases and no record, or no phases of one, and those whose record counts
#: another finish than their row holds, which is how a migration marks one with no weights stale. A task with a turn has
#: phases only. The half second is past what storing a finish rounds off.
_UNRECORDED = (
    "SELECT task.id FROM tasks AS task WHERE task.completed_on IS NOT NULL "
    f"AND (((NOT EXISTS (SELECT 1 FROM {spend_records.name} AS record WHERE record.task_id = task.id) "
    f"OR NOT EXISTS (SELECT 1 FROM {spend_record_phases.name} AS held WHERE held.task_id = task.id)) "
    f"AND (EXISTS (SELECT 1 FROM {spend_weights.name} AS weight WHERE weight.task_id = task.id) "
    f"OR EXISTS (SELECT 1 FROM {spend_record_phases.name} AS held WHERE held.task_id = task.id))) "
    f"OR EXISTS (SELECT 1 FROM {spend_records.name} AS record WHERE record.task_id = task.id "
    "AND abs(julianday(record.finished_on) - julianday(task.completed_on)) * 86400 > 0.5))"
)


def _asked(cells: Collection[Cell], since: float) -> dict[str, str]:
    return {"cells": json.dumps(list(cells)), "since": stored(since)}


def norms_of(engine: Engine, cells: Collection[Cell], since: float) -> dict[Cell, spend.Norms]:
    """The medians of each of `cells` whose newest task finished at or after `since`."""
    if not cells:
        return {}
    with engine.connect() as db:
        rows = json.loads(db.exec_driver_sql(_NORMS, _asked(cells, since)).scalar_one())
    found: dict[Cell, dict[tuple[str, str | None], float]] = defaultdict(dict)
    for kind, size, phase, profile, median in rows:
        found[kind, size][phase, profile or None] = median
    return dict(found)


def peers_of(
    engine: Engine, cells: Collection[Cell], since: float
) -> dict[Cell, dict[str, list[tuple[str, int, float]]]]:
    """Each task in the norm of each of `cells` `norms_of` answers for, as the (profile, steps, wte) of each profile it
    ran a phase on."""
    if not cells:
        return {}
    with engine.connect() as db:
        rows = json.loads(db.exec_driver_sql(_PEERS, _asked(cells, since)).scalar_one())
    found: dict[Cell, dict[str, list[tuple[str, int, float]]]] = defaultdict(lambda: defaultdict(list))
    for kind, size, task, profile, wte, steps in rows:
        found[kind, size][task].append((profile, steps, wte))
    return dict(found)


def newest_event(engine: Engine) -> int:
    """The newest machine event's `seq`."""
    with engine.connect() as db:
        return db.execute(select(func.coalesce(func.max(machine_events.c.seq), 0))).scalar_one()


def appended(engine: Engine, seq: int) -> set[str]:
    """The key of each task a machine event recorded after `seq` names."""
    # SQLite's unary `+` keeps the pass on the `seq` index: through the task index it reads every event
    unindexed = literal_column(f"+{machine_events.name}.task_id")
    query = select(task_uuid.key_of(machine_events.c.task_id)).where(machine_events.c.seq > seq, unindexed.is_not(None))
    with engine.connect() as db:
        return set(db.scalars(query.distinct()))


def to_start_from(engine: Engine, now: float) -> set[str]:
    """The key of each task a start weighs (`ReadModel.unweighed`): the ones a norm read now may count, and every
    finished one with spend and no stored weights, which the list of what tasks spent reads."""
    return ReadModel(engine).unweighed(datetime.fromtimestamp(now - spend.PEER_HOURS * 3600, UTC))


def read_since(now: float) -> float:
    """The earliest finish a stored weight needs to be in a norm read from `now` on: a norm is read for a window after
    its newest finish and counts the tasks of the window before that."""
    return now - 2 * spend.PEER_HOURS * 3600


def weights_of(engine: Engine, uuids: Collection[str] = (), cells: Collection[Cell] = ()) -> list[dict]:
    """The stored weights rows of the tasks with `uuids`, or of the tasks of `cells`."""
    columns = [column for column in spend_weights.c if column.name != "id"]
    held = spend_weights.c.task_id.in_(uuids)
    for kind, size in cells:
        held |= (spend_weights.c.kind == kind) & (spend_weights.c.size == size)
    with engine.connect() as db:
        rows = db.execute(select(*columns).where(held)).mappings().all()
    return [dict(row) | {"finished_on": row["finished_on"].timestamp()} for row in rows]


def unrecorded(engine: Engine) -> set[str]:
    """The UUID of each finished task `_UNRECORDED` names: new, edited, marked stale, or weighed before records were kept."""
    with engine.connect() as db:
        return set(db.exec_driver_sql(_UNRECORDED).scalars())


def records_of(engine: Engine, uuids: Collection[str], cells: Collection[Cell]) -> list[dict]:
    """The `spend_records` rows of the tasks with `uuids`, or of the tasks of `cells`."""
    columns = [column for column in spend_records.c if column.name != "id"]
    held = spend_records.c.task_id.in_(uuids)
    for kind, size in cells:
        held |= (spend_records.c.kind == kind) & (spend_records.c.size == size)
    with engine.connect() as db:
        rows = db.execute(select(*columns).where(held)).mappings().all()
    return [dict(row) | {"finished_on": row["finished_on"].timestamp()} for row in rows]


def step_medians_of(engine: Engine, cells: Collection[Cell]) -> dict[tuple[str, int, str], tuple]:
    """The (steps, `wte` per step) medians stored for each of `cells`, by (kind, size, profile)."""
    asked = spend_step_medians
    held = [(asked.c.kind == kind) & (asked.c.size == size) for kind, size in cells]
    if not held:
        return {}
    with engine.connect() as db:
        rows = db.execute(select(asked).where(or_(*held))).mappings().all()
    return {(row["kind"], row["size"], row["profile"]): (row["steps"], row["wte_per_step"]) for row in rows}


def phases_of(engine: Engine, uuids: Collection[str]) -> dict[str, str]:
    """The stored phases of each of `uuids` that has them, as their JSON."""
    held = spend_record_phases.c
    with engine.connect() as db:
        rows = db.execute(select(held.task_id, held.phases).where(held.task_id.in_(uuids))).all()
    return {task: phases for task, phases in rows}


def recorded_phases_of(engine: Engine, uuids: Collection[str]) -> dict[str, tuple[str, int, str]]:
    """The cell (kind, size) and stored phases of the record of each of `uuids`."""
    record, held = spend_records.c, spend_record_phases.c
    query = select(record.task_id, record.kind, record.size, held.phases).join_from(
        spend_records, spend_record_phases, held.task_id == record.task_id
    )
    with engine.connect() as db:
        rows = db.execute(query.where(record.task_id.in_(uuids))).all()
    return {task: (kind, size, phases) for task, kind, size, phases in rows}
