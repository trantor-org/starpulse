"""The record of what a task spent beside its norm: `GET /api/v1/spend` lists one per finished task, and
filtered by `taskId` it answers one task's.

`SpendNorm` keeps a finished task's record (`spend_records`, its phases in `spend_record_phases`) and each cell's step
medians (`spend_step_medians`) as the cell's weights move (`recomputed`), so the list weighs nothing per request. A norm
is answered only while its cell's newest task finished in the window a read takes."""

import json
from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping, Sequence
from datetime import datetime
from typing import Any, NamedTuple

from sqlalchemy import Engine

from starpulse.contracts.requests.filters import Term
from starpulse.contracts.tasks.keys import reply_key_parts
from starpulse.event_log.database.pinned import connected
from starpulse.event_log.readmodel.filter_sql import clause
from starpulse.event_log.readmodel.read_model import ReadModel
from starpulse.event_log.schema.tables import from_stored, spend_norms, spend_records, stored
from starpulse.event_log.writer.writes import SpendMedian, SpendRecord, SpendRecordPhases, SpendStepMedian
from starpulse.history.model import cells, spend
from starpulse.history.model.spend import Weight
from starpulse.views.adapters.outbound.spend import norms as norm_reads
from starpulse.views.adapters.outbound.spend.reply import SESSIONS_OF, real

__all__ = ["Recomputed", "detailed", "listed", "recomputed", "records"]

Cell = tuple[str, int]

#: `held`: every record, its norm while its cell is in `fresh`; the filter and the page order are read from one index.
_FRESH = (
    f"fresh AS MATERIALIZED (SELECT kind, size FROM {spend_norms.name} "
    f"WHERE phase = '{spend.WHOLE}' AND profile = '' AND finished_on >= :since)"
)
_IN_FRESH = "({table}.kind, {table}.size) IN (SELECT kind, size FROM fresh)"
_LIST = (
    f"WITH {_FRESH}, held AS (SELECT record.task_id AS task, record.finished_on AS completed_on, record.wte, "
    f"iif({_IN_FRESH.format(table='record')}, record.norm, NULL) AS norm FROM {spend_records.name} AS record) "
    "SELECT (SELECT count(*) FROM held WHERE {where}), "
    "json_group_array(json_array(record.id, task.id, task.key, task.title, "
    f"nullif(task.kind, ''), task.size, page.completed_on, ({SESSIONS_OF.format(task='task.id')}), record.steps, "
    f"{real('record.wte')}, {real('page.norm')}, record.profile, "
    f"iif({_IN_FRESH.format(table='record')}, record.steps_median, NULL), "
    f"iif({_IN_FRESH.format(table='record')}, record.wte_per_step_median, NULL)) "
    "ORDER BY page.completed_on, page.task) "
    "FROM (SELECT * FROM held WHERE {where} AND {following} ORDER BY completed_on, task LIMIT :limit) AS page "
    f"CROSS JOIN {spend_records.name} AS record ON record.task_id = page.task "
    "CROSS JOIN tasks AS task ON task.id = page.task"
)
_AFTER = "(completed_on, task) > (:on, :task)"


def listed(
    engine: Engine, groups: Sequence[Sequence[Term]], after: tuple[datetime, str] | None, limit: int, since: float
) -> tuple[list[dict[str, Any]], int]:
    """The first `limit` records past `after` (a completion time and task) of the finished tasks that meet `groups` over
    their completion time and ratio, oldest completion first, and how many meet `groups` in all. Each answers the norm
    of a cell whose newest task finished at or after `since`."""
    params: dict[str, Any] = {"limit": limit, "since": stored(since)}
    where = clause(groups, params, {"completedOn": "completed_on", "normRatio": "wte / norm"})
    if after:
        params |= {"on": stored(after[0]), "task": after[1]}
    with connected(engine) as db:
        total, held = db.exec_driver_sql(_LIST.format(where=where, following=_AFTER if after else "1"), params).one()
    return records(json.loads(held)), total


def records(rows: Iterable[Sequence[Any]]) -> list[dict[str, Any]]:
    """The record of each of `rows`: (the stored record's id, None for none, task UUID, key, title, kind, size, stored
    completion, sessions, steps, `wte`, norm, main profile, median steps, median `wte` per step)."""
    found = []
    for record, uuid, key, title, kind, size, completed, sessions, steps, wte, norm, main, *medians in rows:
        steps_median, per_step = medians if main else (None, None)
        weight = Weight(wte, steps, norm, overcounted=False, steps_median=steps_median, wte_per_step_median=per_step)
        found.append(
            {
                "id": record,
                "taskId": uuid,
                "key": key,
                **reply_key_parts(key),
                "title": title,
                "kind": kind,
                "size": size,
                "profile": spend.record_profile(main),
                "completedOn": from_stored(completed) if completed else None,
                "sessions": sessions,
                "steps": steps,
                "wte": wte,
                "normWte": norm,
                "normRatio": weight.norm_ratio,
                "stepsRatio": weight.steps_ratio,
                "wtePerStepRatio": weight.wte_per_step_ratio,
            }
        )
    return found


def detailed(
    engine: Engine, records: Sequence[Mapping[str, Any]], since: float, overcounted: Collection[str]
) -> list[dict[str, Any]]:
    """Each of `records` with its `phases`, as the single read answers them: each against the median of its cell's norm
    whose newest task finished at or after `since`, and marked for the keys `overcounted`."""
    held = norm_reads.recorded_phases_of(engine, [record["taskId"] for record in records])
    norms = norm_reads.norms_of(engine, {(kind, size) for kind, size, _ in held.values() if kind}, since)
    found = []
    for record in records:
        kind, size, stored_phases = held.get(record["taskId"], ("", 0, "[]"))
        cell = (kind, size) if kind else None
        phases = []
        for phase in json.loads(stored_phases):
            phase.pop("built", None)
            norm, used = spend.phase_norm(norms.get((kind, size), {}), phase["phase"], phase.pop("profile"))
            phases.append(
                phase
                | {
                    "overcounted": record["key"] in overcounted,
                    "phaseNormWte": norm,
                    "normProfile": used,
                    "noNormReason": None if norm is not None else spend.why_no_norm(cell),
                    "phaseAboveNorm": norm is not None
                    and not spend.whole_turns(phase["steps"], phase["wte"])
                    and phase["wte"] > spend.FLAG_RATIO * norm,
                }
            )
        found.append({**record, "phases": phases})
    return found


def _stored_phases(phases: Mapping[str, Mapping[str, Any]]) -> str:
    """`spend.phases` of one task as `spend_record_phases` holds them."""
    return json.dumps(
        [
            {"phase": name, "profile": row["profile"], "steps": row["steps"], "input": row["input"]}
            | {"output": row["output"], "cacheRead": row["cache_read"], "cacheWrite": row["cache_write"]}
            | {"wte": row["wte"], "compactions": row["compactions"], "models": row["models"]}
            | {"backgroundModels": row["background_models"], "built": row["built"]}
            for name, row in phases.items()
        ],
        separators=(",", ":"),
    )


class Recomputed(NamedTuple):
    """The records, phases and step medians a pass moves, as `KeepSpendNorm` takes them."""

    recorded: list[str]
    records: list[SpendRecord]
    phased: list[str]
    phases: list[SpendRecordPhases]
    stepped: list[Cell]
    medians: list[SpendStepMedian]


def recomputed(
    engine: Engine,
    changed: Collection[str],
    weighed: Sequence[Mapping[str, Any]],
    touched: Collection[Cell],
    norms: Sequence[SpendMedian],
    spent: Mapping[str, Mapping[str, Mapping[str, Any]]],
) -> Recomputed:
    """The records, phases and step medians that differ from those stored, once the tasks `changed` hold the weights rows
    `weighed` and the cells `touched` the norm rows `norms`: of those tasks, of every record of those cells, and of each
    task of `spent`, whose `spend.phases` this pass read."""
    owed = set(changed) | set(spent)
    held = {row["task_id"]: row for row in norm_reads.records_of(engine, owed, touched)}
    owed |= held.keys()
    if not owed and not touched:
        return Recomputed([], [], [], [], [], [])
    # read now, not from the record, so a task edited out of its cell between two passes is weighed where it went
    finished = {
        task.uuid: (task.finished_on.timestamp(), cells.cell_of({key: task._asdict()}, key) or spend.NO_CELL)
        for key, task in ReadModel(engine).spend_tasks_of(owed).items()
        if task.finished_on
    }
    needed = (set(touched) | {cell for _, cell in finished.values()}) - {spend.NO_CELL}
    rows = [row for row in norm_reads.weights_of(engine, owed, needed) if row["task_id"] not in changed]
    rows += [dict(row) for row in weighed]
    totals = _peer_totals(rows, needed)
    phased: defaultdict[str, dict[str, tuple[str, float, int]]] = defaultdict(dict)
    built: dict[str, str] = {}
    for row in rows:
        phased[row["task_id"]][row["phase"]] = (row["profile"], row["wte"], row["steps"])
        built[row["task_id"]] = row["built"]
    # a task with a turn stores no weights: its record is of the phases this pass read, or else of those stored
    stored_phases = norm_reads.phases_of(engine, owed)
    unweighted = {
        uuid: {row["phase"]: row for row in json.loads(held_as)}
        for uuid, held_as in stored_phases.items()
        if uuid not in spent and uuid not in phased
    }
    for uuid, own in (unweighted | dict(spent)).items():
        if own:
            phased[uuid] = {name: (row["profile"], row["wte"], row["steps"]) for name, row in own.items()}
            built[uuid] = next(iter(own.values())).get("built", "")
    passed: defaultdict[Cell, dict[tuple[str, str | None], float]] = defaultdict(dict)
    for median in norms:
        passed[median.kind, median.size][median.phase, median.profile or None] = median.median
    held_norms = norm_reads.norms_of(engine, needed - set(touched), 0.0) | passed
    found = _weighed_records(finished, phased, built, held_norms, totals)
    moved = sorted(uuid for uuid in owed if held.get(uuid) != found.get(uuid))
    medians = {
        (*cell, profile): pair for cell in needed for profile, pair in spend.cell_medians(totals.get(cell, {})).items()
    }
    medians = {key: pair for key, pair in medians.items() if pair != (None, None)}
    stored_medians = norm_reads.step_medians_of(engine, needed)
    stepped = sorted({key[:2] for key, _ in medians.items() ^ stored_medians.items()})
    phases = {uuid: _stored_phases(rows) for uuid, rows in spent.items() if uuid in found}
    phases = {uuid: held_as for uuid, held_as in phases.items() if stored_phases.get(uuid) != held_as}
    reopened = stored_phases.keys() - found.keys()
    return Recomputed(
        moved,
        [SpendRecord(**found[uuid]) for uuid in moved if uuid in found],
        sorted(reopened | phases.keys()),
        [SpendRecordPhases(task_id=uuid, phases=held_as) for uuid, held_as in phases.items()],
        stepped,
        [
            SpendStepMedian(kind=kind, size=size, profile=profile, steps=steps, wte_per_step=wte_per_step)
            for (kind, size, profile), (steps, wte_per_step) in medians.items()
            if (kind, size) in stepped
        ],
    )


def _peer_totals(
    rows: Iterable[Mapping[str, Any]], needed: Collection[Cell]
) -> dict[Cell, dict[str, tuple[str, int, float]]]:
    """`spend.peer_totals` of each of `needed`: its weights rows' tasks finished in the window before its newest."""
    by_cell: defaultdict[Cell, list[Mapping[str, Any]]] = defaultdict(list)
    for row in rows:
        by_cell[row["kind"], row["size"]].append(row)
    found = {}
    for cell in needed:
        held = by_cell.get(cell, [])
        newest = max((row["finished_on"] for row in held), default=0.0)
        peers: defaultdict[str, defaultdict[str, list[float]]] = defaultdict(lambda: defaultdict(lambda: [0, 0.0]))
        for row in held:
            if row["finished_on"] >= newest - spend.PEER_HOURS * 3600:
                spent = peers[row["task_id"]][row["built"] or row["profile"]]
                spent[0] += row["steps"]
                spent[1] += row["wte"]
        found[cell] = spend.peer_totals(
            {task: [(profile, int(steps), wte) for profile, (steps, wte) in own.items()] for task, own in peers.items()}
        )
    return found


def _weighed_records(
    finished: Mapping[str, tuple[float, Cell]],
    phased: Mapping[str, Mapping[str, tuple[str, float, int]]],
    built: Mapping[str, str],
    norms: Mapping[Cell, spend.Norms],
    totals: Mapping[Cell, Mapping[str, tuple[str, int, float]]],
) -> dict[str, dict[str, Any]]:
    """The `spend_records` row of each of `finished` (its finish and cell) that has a phase."""
    outside: dict[tuple[Cell, str], tuple[float | None, float | None]] = {}
    found = {}
    for uuid, (finished_on, cell) in finished.items():
        if not (own := phased.get(uuid)):
            continue
        main, steps, wte, norm = spend.stored_totals(own, norms.get(cell, {}), built.get(uuid, ""))
        peers = totals.get(cell, {})
        if uuid in peers:
            medians = spend.peer_medians(uuid, main, peers)
        elif (cell, main) in outside:
            medians = outside[cell, main]
        else:  # every task that is no peer of the cell is weighed against the same medians
            medians = outside[cell, main] = spend.peer_medians(uuid, main, peers)
        found[uuid] = {
            "task_id": uuid,
            "finished_on": finished_on,
            "kind": cell[0],
            "size": cell[1],
            "profile": main,
            "steps": steps,
            "wte": round(wte, 6),
            "norm": None if norm is None else round(norm, 6),
            "steps_median": medians[0],
            "wte_per_step_median": medians[1],
        }
    return found
