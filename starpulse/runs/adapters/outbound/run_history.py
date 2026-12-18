"""The Run History and the Run read model folded from it.

`record` appends an entry to the history, folds it onto `runs` and `workflows`, and publishes it to `runs:events` in one
transaction: all three happen or none does, so the stream never holds an entry the history lacks, and `refold` rebuilds
the read model from the history alone, reading no stream.
"""

import json
import logging
import uuid
from collections.abc import Collection, Mapping, Sequence
from datetime import UTC, datetime
from functools import cache
from typing import TYPE_CHECKING, Any

from sqlalchemy import Connection, Engine, Select, bindparam, delete, select
from sqlalchemy.dialects import sqlite
from sqlalchemy.dialects.sqlite import Insert

from starpulse.event_log.bucket import Bucket
from starpulse.event_log.event_log import queue_event
from starpulse.event_log.tables import run_history, runs, workflows
from starpulse.runs.model import job_rows, run_events, run_fold
from starpulse.runs.model.run_fold import UNSETTLED, Rows

if TYPE_CHECKING:
    from starpulse.event_log.event_log import EventLog

__all__ = ["import_report", "import_state", "record", "refold", "stored_jobs", "stored_week", "unsettled"]

logger = logging.getLogger(__name__)

_RUN_KEY = ("instance", "workflow", "run_id")
_FLOW_KEY = ("instance", "workflow")
#: The keys under which a worker kept each instance's report in the `state` bucket, before the history held its workflows.
_LEGACY = "runs."
#: The event ids of an instance's imported report are `import:<instance>:<n>`, the first being `:0`.
_IMPORT = "import:"


def record(log: EventLog, event_id: str, fields: Mapping[str, Any]) -> bool:
    """Append `fields`, a `runs:events` entry with its `instance`, to the history and publish it, in one transaction;
    false, with nothing written, when the store would not take it."""
    try:
        with log.engine.begin() as db:
            queue_event(db, run_events.STREAM, fields, event_id)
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
        _APPEND,
        {
            "event_id": event_id,
            "event": entry["event"],
            "instance": entry["instance"],
            "workflow": entry["workflow"],
            "run_id": entry.get("run_id"),
            "occurred_at": entry["time"],
            "payload": dict(entry),
        },
    )
    if not held.rowcount:
        return
    flow = (entry["instance"], entry["workflow"])
    rows, key = Rows(), (*flow, entry.get("run_id", ""))
    if found := _load(db, runs, key, _RUN_KEY):
        rows.runs[key] = found
    found_flow = _load(db, workflows, flow, _FLOW_KEY)
    if found_flow:
        rows.workflows[flow] = found_flow
    run_fold.apply(rows, entry)
    _save(db, runs, _RUN_KEY, rows.runs)
    if rows.workflows[flow] != found_flow:  # a step event leaves a workflow the model holds as it is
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


def import_report(engine: Engine, instance: str, dags: list[dict[str, Any]], start_url: str, now: float) -> bool:
    """Append `instance`'s report `dags` to the history as synthetic events and fold them, once: false, with nothing
    written, when the instance was imported before, whatever its report says now, or the report names no workflow. The
    events are not published to `runs:events`: no reader of the stream would draw them twice."""
    entries = job_rows.report_entries(instance, dags, start_url, now)
    first = f"{_IMPORT}{instance}:0"
    with engine.begin() as db:
        if not entries or db.scalar(select(run_history.c.event_id).where(run_history.c.event_id == first)):
            return False
        for number, entry in enumerate(entries):
            append(db, f"{_IMPORT}{instance}:{number}", entry)
    return True


def import_state(engine: Engine, bucket: Bucket, start_urls: Mapping[str, str], now: float) -> list[str]:
    """Import the report each instance of `start_urls` kept in `bucket` that the history does not hold yet, and delete
    every kept report, the bucket holding none from here on; the instances imported. A bucket or a report that cannot be
    read imports and deletes nothing for it, and the next start tries again."""
    try:
        kept = bucket.entries(_LEGACY + ">")
    except Exception:
        logger.warning("run history: the kept reports were not read", exc_info=True)
        return []
    imported = []
    for key, value in kept.items():
        instance = key.removeprefix(_LEGACY)
        try:
            if instance in start_urls and import_report(
                engine, instance, json.loads(value)["dags"], start_urls[instance], now
            ):
                imported.append(instance)
            bucket.delete(key)
        except Exception:
            logger.warning("run history: the report of %s was not imported", instance, exc_info=True)
    return imported


def stored_jobs(engine: Engine, now: float, names: Collection[str] | None = None) -> list[dict[str, Any]]:
    """Every workflow the Run read model holds as the page draws it at `now` (`job_rows.dags_of`), or only those named
    `<instance>/<workflow>` in `names`: the rows are read in the order they were written, and of the runs only those
    the page draws: each workflow's unsettled and newest, and of its last day the newest failed and newest closed. The
    page reads this on each request, so each workflow's rows are sought by index (`ix_runs_history`, `ix_runs_unsettled`)
    and the rest are never read or decoded."""
    if names is not None and not names:
        return []
    floor = _text_of(now - job_rows.WINDOW_S)
    live = ",".join(f"'{status}'" for status in sorted(UNSETTLED))  # spelled out, for the planner to match the index
    asked = tuple(names or ())
    only = "" if names is None else f"WHERE instance || '/' || workflow IN ({','.join('?' * len(asked))})"
    seek = "SELECT rowid FROM runs WHERE instance = :instance AND workflow = :workflow"
    newest = "ORDER BY started_at DESC, rowid DESC"
    fresh = "AND coalesce(finished_at, started_at, '') >= :floor"
    per_flow = (
        f"SELECT {','.join(_RUN_COLUMNS)} FROM runs WHERE rowid IN ("
        # named, since the planner may take the covering history index and walk the workflow's whole history
        f"SELECT rowid FROM runs INDEXED BY ix_runs_unsettled "
        f"WHERE instance = :instance AND workflow = :workflow AND status IN ({live}) "
        f"UNION SELECT * FROM ({seek} {newest} LIMIT 1) "
        f"UNION SELECT * FROM ({seek} AND status = 'failed' {fresh} {newest} LIMIT :failed) "
        f"UNION SELECT * FROM ({seek} AND status NOT IN ({live}) {fresh} {newest} LIMIT :closed)) ORDER BY rowid"
    )
    shown = {"floor": floor, "failed": job_rows.FAILED_SHOWN, "closed": job_rows.CLOSED_SHOWN}
    with engine.connect() as db:
        flows = db.exec_driver_sql(
            f"SELECT {','.join(_FLOW_COLUMNS)} FROM workflows {only} ORDER BY rowid", asked
        ).fetchall()
        held = [
            row
            for instance, workflow, *_ in flows
            for row in db.exec_driver_sql(per_flow, {"instance": instance, "workflow": workflow, **shown})
        ]
    return job_rows.dags_of(
        Rows(
            runs={(row[0], row[1], row[2]): _stored(row, _RUN_COLUMNS) for row in held},
            workflows={(row[0], row[1]): _stored(row, _FLOW_COLUMNS) for row in flows},
        ),
        now,
    )


def stored_job_names(engine: Engine) -> list[str]:
    """Each workflow's `<instance>/<workflow>` name, in the order `stored_jobs` draws them, reading no run."""
    with engine.connect() as db:
        return [
            f"{instance}/{workflow}"
            for instance, workflow in db.exec_driver_sql("SELECT instance, workflow FROM workflows ORDER BY rowid")
        ]


def unsettled(engine: Engine, instance: str) -> set[str]:
    """The ids of the runs of `instance` the Run read model holds as not over."""
    marks = ",".join("?" * len(UNSETTLED))
    with engine.connect() as db:
        found = db.exec_driver_sql(
            f"SELECT run_id FROM runs WHERE instance = ? AND status IN ({marks})", (instance, *sorted(UNSETTLED))
        )
        return {row[0] for row in found}


def stored_week(engine: Engine, now: float, names: Collection[str] | None = None) -> dict[str, dict[str, Any]]:
    """The statistics of the week to `now` (`job_rows.stats_of`) of each workflow with a run that began in it, by its
    name `<instance>/<workflow>`, or only of those named in `names`: the Jobs view reads them, no adapter reports them."""
    if names is not None and not names:
        return {}
    asked = tuple(names or ())
    only = "" if names is None else f"AND instance || '/' || workflow IN ({','.join('?' * len(asked))})"
    with engine.connect() as db:
        week = db.exec_driver_sql(f"{_SPANS} {only}", (_text_of(now - job_rows.STATS_WINDOW_S), *asked)).fetchall()
    return {f"{instance}/{workflow}": found for (instance, workflow), found in job_rows.stats_of(week).items()}


#: What the statistics read of each run that began in the week: its workflow, its status and how long it lasted when it is over
#: (a Julian day is a day to the microsecond; the seconds are rounded to the millisecond).
_SPANS = (
    "SELECT instance, workflow, status, round((julianday(finished_at) - julianday(started_at)) * 86400.0, 3) "
    "FROM runs WHERE started_at >= ?"
)
_RUN_COLUMNS = [
    "instance", "workflow", "run_id", "status", "started_at", "finished_at", "task", "pr", "commit_sha", "attempt",
    "failure", "url", "raw", "params", "steps",
]  # fmt: skip
_FLOW_COLUMNS = ["instance", "workflow", "schedule", "pool", "rerun", "start_url"]
_JSON = frozenset({"params", "steps", "schedule", "rerun"})
_TIMES = frozenset({"started_at", "finished_at"})


def _text_of(at: float) -> str:
    """`at` as the database holds a time (`UtcDateTime`)."""
    return datetime.fromtimestamp(at, UTC).strftime("%Y-%m-%d %H:%M:%S.%f")


def _stored(row: Sequence[Any], columns: Sequence[str]) -> dict[str, Any]:
    """A row of the driver as the fold holds it: without its key, a time as epoch seconds and JSON decoded."""
    held: dict[str, Any] = {}
    for column, value in zip(columns, row, strict=True):
        if column in ("instance", "workflow", "run_id") or value is None:
            held[column] = value
        elif column in _TIMES:
            held[column] = datetime.fromisoformat(value).replace(tzinfo=UTC).timestamp()
        else:
            held[column] = json.loads(value) if column in _JSON else value
    return {column: held[column] for column in columns if column not in ("instance", "workflow", "run_id")}


def _row(found: Mapping[str, Any], names: tuple[str, ...]) -> dict[str, Any]:
    """A stored row as the fold holds it: without its id and key, a time as epoch seconds."""
    return {
        column: value.timestamp() if column in ("started_at", "finished_at") and value is not None else value
        for column, value in found.items()
        if column not in ("id", *names)
    }


def _id(*key: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, "/".join(map(str, key))))


#: The statements of an append, each built once: they run under the store's write lock, where building one costs more than
#: running it.
_APPEND = sqlite.insert(run_history).on_conflict_do_nothing(index_elements=["event_id"])


@cache
def _selecting(table: Any, names: tuple[str, ...]) -> Select[Any]:
    return select(table).where(*(table.c[name] == bindparam(name) for name in names))


@cache
def _upserting(table: Any, names: tuple[str, ...], columns: tuple[str, ...]) -> Insert:
    insert = sqlite.insert(table)
    return insert.on_conflict_do_update(
        index_elements=list(names), set_={name: insert.excluded[name] for name in columns}
    )


def _load(db: Connection, table: Any, key: tuple[str, ...], names: tuple[str, ...]) -> dict[str, Any] | None:
    found = db.execute(_selecting(table, names), dict(zip(names, key, strict=True))).mappings().first()
    if found is None:
        return None
    return _row(found, names)


def _save(db: Connection, table: Any, names: tuple[str, ...], rows: Mapping[Any, dict[str, Any]]) -> None:
    for key, row in rows.items():
        db.execute(_upserting(table, names, tuple(row)), {"id": _id(*key), **dict(zip(names, key, strict=True)), **row})
