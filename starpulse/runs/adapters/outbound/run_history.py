"""The Run History and the Run read model folded from it.

`record` appends an entry to the history, folds it onto `runs` and `workflows`, and publishes it to `runs:events` in one
transaction: all three happen or none does, so the stream never holds an entry the history lacks, and `refold` rebuilds
the read model from the history alone, reading no stream.
"""

import logging
import uuid
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

from sqlalchemy import Connection, Engine, and_, delete, func, select
from sqlalchemy.dialects import sqlite

from starpulse.contracts.stamps import iso_utc
from starpulse.event_log.event_log import insert_event
from starpulse.event_log.tables import run_history, runs, workflows
from starpulse.runs.model import run_events, run_fold
from starpulse.runs.model.run_fold import Rows

if TYPE_CHECKING:
    from starpulse.event_log.event_log import EventLog

__all__ = ["pushed", "record", "refold"]

logger = logging.getLogger(__name__)

_RUN_KEY = ("instance", "workflow", "run_id")
_FLOW_KEY = ("instance", "workflow")


def record(log: EventLog, event_id: str, fields: Mapping[str, Any]) -> bool:
    """Append `fields`, a `runs:events` entry with its `instance`, to the history and publish it, in one transaction;
    false, with nothing written, when the store would not take it."""
    try:
        with log.engine.begin() as db:
            insert_event(db, run_events.STREAM, fields, event_id)
            append(db, event_id, fields)
    except Exception as exc:
        logger.warning("run history: append of %s failed: %s", event_id, exc)
        return False
    log.committed()
    return True


def append(db: Connection, event_id: str, entry: Mapping[str, Any]) -> None:
    """Add `entry` to the history and fold it onto the rows it moves in `db`'s transaction; an entry the history holds
    folds nothing again."""
    held = db.execute(
        sqlite.insert(run_history)
        .values(
            event_id=event_id,
            event=entry["event"],
            instance=entry["instance"],
            workflow=entry["workflow"],
            run_id=entry.get("run_id"),
            occurred_at=entry["time"],
            payload=dict(entry),
        )
        .on_conflict_do_nothing(index_elements=["event_id"])
    )
    if not held.rowcount:
        return
    flow = (entry["instance"], entry["workflow"])
    rows, key = Rows(), (*flow, entry.get("run_id", ""))
    if found := _load(db, runs, key, _RUN_KEY):
        rows.runs[key] = found
    if found := _load(db, workflows, flow, _FLOW_KEY):
        rows.workflows[flow] = found
    run_fold.apply(rows, entry)
    _save(db, runs, _RUN_KEY, rows.runs)
    _save(db, workflows, _FLOW_KEY, rows.workflows)


def refold(db: Connection) -> tuple[int, int]:
    """Delete every `runs` and `workflows` row and fold the history again in the order it was appended; the rows left
    and the entries read."""
    rows = Rows()
    count = 0
    for payload in db.execute(select(run_history.c.payload).order_by(run_history.c.seq)).scalars():
        run_fold.apply(rows, payload)
        count += 1
    db.execute(delete(runs))
    db.execute(delete(workflows))
    _save(db, runs, _RUN_KEY, rows.runs)
    _save(db, workflows, _FLOW_KEY, rows.workflows)
    return len(rows.runs) + len(rows.workflows), count


def pushed(engine: Engine) -> Callable[[], dict[str, dict[str, Any]]]:
    """What the runs worker draws of the workflows pushed to the ingest at start: each `<instance>/<workflow>` as its
    newest run left it, with no outcomes of earlier runs, schedule or statistics."""

    def load() -> dict[str, dict[str, Any]]:
        with engine.connect() as db:
            known = [(row["instance"], row["workflow"]) for row in db.execute(select(workflows)).mappings()]
            newest = (
                select(runs.c.instance, runs.c.workflow, func.max(runs.c.started_at).label("at"))
                .group_by(runs.c.instance, runs.c.workflow)
                .subquery()
            )
            latest = {
                (row["instance"], row["workflow"]): row
                for row in db.execute(
                    select(runs).join(
                        newest,
                        and_(
                            runs.c.instance == newest.c.instance,
                            runs.c.workflow == newest.c.workflow,
                            runs.c.started_at == newest.c.at,
                        ),
                    )
                ).mappings()
            }
        return {
            f"{instance}/{name}": _dag(f"{instance}/{name}", latest.get((instance, name))) for instance, name in known
        }

    return load


def _dag(name: str, run: Mapping[str, Any] | None) -> dict[str, Any]:
    steps = [
        {
            "name": step,
            "depends": fact["depends"],
            "status": fact["status"],
            "kind": None,
            "precondition": None,
            "lock": None,
            "last": [],
        }
        for step, fact in (run["steps"] if run else {}).items()
    ]
    return {
        "name": name,
        "status": run["status"] if run else "not_started",
        "runId": run["run_id"] if run else "",
        "startedAt": iso_utc(run["started_at"].timestamp()) if run and run["started_at"] else "",
        "finishedAt": iso_utc(run["finished_at"].timestamp()) if run and run["finished_at"] else "",
        "steps": steps,
        "schedule": [],
        "stats": None,
        "rerun": None,
    }


def _id(*key: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, "/".join(map(str, key))))


def _load(db: Connection, table: Any, key: tuple[str, ...], names: tuple[str, ...]) -> dict[str, Any] | None:
    found = (
        db.execute(select(table).where(*(table.c[name] == value for name, value in zip(names, key, strict=True))))
        .mappings()
        .first()
    )
    if found is None:
        return None
    row = {column: value for column, value in found.items() if column not in ("id", *names)}
    return {
        column: value.timestamp() if column in ("started_at", "finished_at") and value is not None else value
        for column, value in row.items()
    }


def _save(db: Connection, table: Any, names: tuple[str, ...], rows: Mapping[Any, dict[str, Any]]) -> None:
    for key, row in rows.items():
        values = {**dict(zip(names, key, strict=True)), **row}
        insert = sqlite.insert(table).values(id=_id(*key), **values)
        db.execute(insert.on_conflict_do_update(index_elements=list(names), set_=row))
