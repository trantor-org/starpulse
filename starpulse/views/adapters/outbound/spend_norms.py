"""The reads of the stored spend norms: each finished task's weights per phase (`spend_weights`) and each cell's medians
(`spend_norms`), which `SpendNorm` keeps (`KeepSpendNorm`), and what it takes to keep them. Each is one statement,
whatever it asks for, and answers one packed row where it may hold many."""

import json
from collections import defaultdict
from collections.abc import Collection
from datetime import UTC, datetime

from sqlalchemy import Engine, func, literal_column, select

from starpulse.event_log.readmodel import task_uuid
from starpulse.event_log.readmodel.read_model import ReadModel
from starpulse.event_log.schema.tables import machine_events, spend_weights, stored
from starpulse.history.model import spend

__all__ = ["appended", "newest_event", "norms_of", "peers_of", "to_start_from", "weights_of"]

Cell = tuple[str, int]


#: The stored cells asked for, as a `WHERE` of `spend_norms AS norm` joined to `json_each(:cells) AS asked`.
_ASKED = (
    "json_each(:cells) AS asked CROSS JOIN spend_norms AS norm ON norm.kind = json_extract(asked.value, '$[0]') "
    "AND norm.size = json_extract(asked.value, '$[1]') AND norm.finished_on >= :since"
)
_NORMS = f"SELECT json_group_array(json_array(norm.kind, norm.size, phase, profile, median)) FROM {_ASKED}"
#: Each task in an asked cell's norm, by phase: the cell's tasks finished in the window before its newest.
_PEERS = (
    "SELECT json_group_array(json_array(peer.kind, peer.size, task.key, peer.profile, peer.wte, peer.steps)) "
    f"FROM {_ASKED} AND norm.phase = '{spend.WHOLE}' AND norm.profile = '' "
    "CROSS JOIN spend_weights AS peer ON peer.kind = norm.kind AND peer.size = norm.size AND peer.finished_on >= "
    f"strftime('%Y-%m-%d %H:%M:%f', norm.finished_on, '-{int(spend.PEER_HOURS)} hours') "
    "CROSS JOIN tasks AS task ON task.id = peer.task_id"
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
    """Each task in the norm of each of `cells` `norms_of` answers for, as the (profile, steps, wte) of each phase."""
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
    """The key of each task a start weighs (`ReadModel.unweighed`). A norm is read for a window after its newest finish
    and counts the tasks of the window before that, and a task with rows from then is weighed again only when an event or
    spend names it."""
    recent, older = (datetime.fromtimestamp(now - windows * spend.PEER_HOURS * 3600, UTC) for windows in (1, 2))
    return ReadModel(engine).unweighed(recent, older)


def weights_of(engine: Engine, uuids: Collection[str] = (), cells: Collection[Cell] = ()) -> list[dict]:
    """The stored weights rows of the tasks with `uuids`, or of the tasks of `cells`."""
    columns = [column for column in spend_weights.c if column.name != "id"]
    held = spend_weights.c.task_id.in_(uuids)
    for kind, size in cells:
        held |= (spend_weights.c.kind == kind) & (spend_weights.c.size == size)
    with engine.connect() as db:
        rows = db.execute(select(*columns).where(held)).mappings().all()
    return [dict(row) | {"finished_on": row["finished_on"].timestamp()} for row in rows]
