"""The Run History and the Run read model folded from it.

`record` appends an entry to the history, folds it onto `runs` and `workflows`, and publishes it to `runs:events` in one
transaction: all three happen or none does, so the stream never holds an entry the history lacks, and `refold` rebuilds
the read model from the history alone, reading no stream. `record` and `import_report` are named writes: the store's
writer makes them (`runs/write_rules`), and a process that routes to none here, folding through the same crate.
"""

import json
import logging
import uuid
from collections.abc import Collection, Mapping, Sequence
from datetime import UTC, datetime
from functools import cache
from typing import TYPE_CHECKING, Any, ClassVar

from pydantic_core import from_json
from sqlalchemy import Connection, Engine, Select, bindparam, delete, func, select
from sqlalchemy.dialects import sqlite
from sqlalchemy.dialects.sqlite import Insert

from starpulse.contracts.values.store_values import RunStatus
from starpulse.event_log.log.event_log import queue_event
from starpulse.event_log.schema.tables import run_history, runs, workflows
from starpulse.event_log.state.bucket import Bucket
from starpulse.event_log.writer.client import write
from starpulse.event_log.writer.writes import Write
from starpulse.runs.model import job_rows, run_events
from starpulse.runs.model.rows import UNSETTLED, Rows, fold

if TYPE_CHECKING:
    from starpulse.event_log.log.event_log import EventLog

__all__ = [
    "import_report",
    "import_state",
    "job_list",
    "listed_jobs",
    "record",
    "refold",
    "stored_job",
    "stored_jobs",
    "unsettled",
]

logger = logging.getLogger(__name__)

_RUN_KEY = ("instance", "workflow", "run_id")
_FLOW_KEY = ("instance", "workflow")
#: The keys under which a worker kept each instance's report in the `state` bucket, before the history held its workflows.
_LEGACY = "runs."
#: The event ids of an instance's imported report are `import:<instance>:<n>`, the first being `:0`.
_IMPORT = "import:"

#: A statement answering one JSON text, and the values of its marks.
type _Ask = tuple[str, tuple[Any, ...]]


class _AppendRun(Write):
    name: ClassVar[str] = "append_run"
    repeatable: ClassVar[bool] = True  # the history and the outbox keep one row an event id
    event_id: str
    entry: dict[str, Any]

    def apply(self, db: Connection) -> None:
        queue_event(db, run_events.STREAM, self.entry, self.event_id)
        append(db, self.event_id, self.entry)


class _ImportRuns(Write):
    name: ClassVar[str] = "import_runs"
    repeatable: ClassVar[bool] = True
    instance: str
    entries: list[dict[str, Any]]

    def apply(self, db: Connection) -> None:
        if not _imported(db, self.instance):
            for number, entry in enumerate(self.entries):
                append(db, f"{_IMPORT}{self.instance}:{number}", entry)


def record(log: EventLog, event_id: str, fields: Mapping[str, Any]) -> bool:
    """Append `fields`, a `runs:events` entry with its `instance`, to the history and publish it, in one transaction;
    false when the store would not take it, or the writer did not say it had, which leaves the entry perhaps written:
    sending the same event id again is safe. An entry that would leave every row as the store holds it is not written."""
    try:
        with log.engine.connect() as db:  # a read, so a reading that says nothing new never takes the write lock
            if not _moves(db, fields):
                return True
        write(log.engine, _AppendRun(event_id=event_id, entry=dict(fields)))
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
            "occurred_on": entry["time"],
            "payload": dict(entry),
        },
    )
    if not held.rowcount:
        return
    flow = (entry["instance"], entry["workflow"])
    rows = _rows(db, entry)
    after = fold(rows, [entry])
    _save(db, runs, _RUN_KEY, after.runs)
    if after.workflows[flow] != rows.workflows.get(flow):  # a step event leaves a workflow the model holds as it is
        _save(db, workflows, _FLOW_KEY, after.workflows)


def _rows(db: Connection, entry: Mapping[str, Any]) -> Rows:
    """The rows `entry` folds onto, as the store holds them."""
    flow = (entry["instance"], entry["workflow"])
    rows, key = Rows(), (*flow, entry.get("run_id", ""))
    if found := _load(db, runs, key, _RUN_KEY):
        rows.runs[key] = found
    if found_flow := _load(db, workflows, flow, _FLOW_KEY):
        rows.workflows[flow] = found_flow
    return rows


def _moves(db: Connection, entry: Mapping[str, Any]) -> bool:
    """Whether folding `entry` adds or changes a row."""
    rows = _rows(db, entry)
    return fold(rows, [entry]) != rows


def refold(db: Connection) -> tuple[int, int]:
    """Delete every `runs` and `workflows` row and fold the history again in the order it was appended; the rows left
    and the entries read."""
    count = db.execute(select(func.count()).select_from(run_history)).scalar_one()
    history = select(run_history.c.payload).order_by(run_history.c.seq)
    rows = fold(Rows(), db.execute(history, execution_options={"yield_per": 10_000}).scalars())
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
    with engine.connect() as db:
        if not entries or _imported(db, instance):
            return False
    write(engine, _ImportRuns(instance=instance, entries=entries))
    return True


def _imported(db: Connection, instance: str) -> bool:
    first = f"{_IMPORT}{instance}:0"
    return db.scalar(select(run_history.c.event_id).where(run_history.c.event_id == first)) is not None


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
    """Every workflow the Run read model holds with its runs at `now` (`job_rows.dags_of`), or only those named
    `<instance>/<workflow>` in `names`: the rows are read in the order they were written, and of the runs only those
    a job draws: each workflow's unsettled and newest, and of its last day the newest failed and newest closed."""
    return job_rows.dags_of(_drawn(engine, now, names, job_rows.FAILED_SHOWN, job_rows.CLOSED_SHOWN), now)


def listed_jobs(engine: Engine, now: float, names: Collection[str] | None = None) -> list[dict[str, Any]]:
    """The workflows the jobs list holds at `now`, those with a run in flight or in the last day, or of them those named
    in `names`: each as `stored_jobs` draws it, of its ended runs only the newest and the day's newest failed one, which
    its row's note reads, with the day's `runCount` and `failureShare`."""
    if names is not None and not names:
        return []
    return _job_list(engine, now, names, ())[0]


def job_list(
    engine: Engine, now: float, tied: Collection[str]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    """`listed_jobs` of every workflow, those named in `tied` that it leaves out as `stored_jobs` draws them, and the name
    of every workflow (`stored_job_names`), all read in one statement."""
    return _job_list(engine, now, None, tied)


def _job_list(
    engine: Engine, now: float, names: Collection[str] | None, tied: Collection[str]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    flows, held, counted = _answers(engine, *_drawing(now, names, failed=1, closed=0), _counting(now, names))
    rows, day = _rows_of(flows, held), _day_of(counted)
    recent = job_rows.recent_of(rows, now)
    quiet = {key: flow for key, flow in rows.workflows.items() if key not in recent.workflows and "/".join(key) in tied}
    return (
        [{**job, **day.get(job["name"], _NO_RUN)} for job in job_rows.dags_of(recent, now)],
        job_rows.dags_of(Rows(rows.runs, quiet), now),
        ["/".join(key) for key in rows.workflows],
    )


def stored_job(engine: Engine, now: float, name: str) -> list[dict[str, Any]]:
    """The workflow `name` as `stored_jobs` draws it, with the day's `runCount`, `failureShare` and `p95Seconds`; none
    when the model holds no such workflow."""
    return stored_bodies(engine, now, (name,))


def stored_bodies(engine: Engine, now: float, names: Collection[str]) -> list[dict[str, Any]]:
    """The workflows named in `names` as `stored_job` holds each, read in as many statements for many as for one."""
    jobs = stored_jobs(engine, now, names)
    if not jobs:
        return []
    with engine.connect() as db:
        rows = db.exec_driver_sql(_lasted(names), (_text_of(now - job_rows.WINDOW_S), *names))
        lasted = {name: from_json(seconds) for name, seconds in rows}
    day = _day(engine, now, names)
    return [
        {**job, **day.get(job["name"], _NO_RUN), "p95Seconds": job_rows.p95_of(lasted.get(job["name"], []))}
        for job in jobs
    ]


def _answers(engine: Engine, *asks: _Ask) -> list[Any]:
    """What each of `asks` answers, all read as one row of one statement: each statement and each row releases and retakes
    the GIL, so a read of several convoys and waits for every other request of the worker."""
    sql = f"SELECT {', '.join(f'({ask})' for ask, _ in asks)}"
    with engine.connect() as db:
        row = db.exec_driver_sql(sql, tuple(mark for _, marks in asks for mark in marks)).one()
    return [from_json(answer) for answer in row]


def _drawn(engine: Engine, now: float, names: Collection[str] | None, failed: int, closed: int) -> Rows:
    """The rows `_drawing` asks for; none for no name."""
    if names is not None and not names:
        return Rows()
    return _rows_of(*_answers(engine, *_drawing(now, names, failed, closed)))


def _drawing(now: float, names: Collection[str] | None, failed: int, closed: int) -> tuple[_Ask, _Ask]:
    """The asks for the workflows named in `names` (all when None) and, of each one's runs, its unsettled and newest and
    the newest `failed` failed and `closed` closed ones of the last day. The page reads this on each request, so each
    workflow's rows are sought by index (`ix_runs_history`, `ix_runs_unsettled`, `ix_runs_failed`), the rest never
    decoded."""
    floor = _text_of(now - job_rows.WINDOW_S)
    asked = tuple(names or ())
    only = _named(names)
    seek = "SELECT rowid FROM runs AS s WHERE s.instance = w.instance AND s.workflow = w.workflow"
    newest = "ORDER BY started_on DESC, rowid DESC"
    fresh = "AND coalesce(finished_on, started_on, '') >= ?"
    picks = [
        # named, since the planner may take the covering history index and walk the workflow's whole history
        f"SELECT rowid FROM runs INDEXED BY ix_runs_unsettled "
        f"WHERE instance = w.instance AND workflow = w.workflow AND status IN ({_LIVE})",
        f"SELECT * FROM ({seek} {newest} LIMIT 1)",
        "SELECT * FROM (SELECT rowid FROM runs INDEXED BY ix_runs_failed "
        f"WHERE instance = w.instance AND workflow = w.workflow AND status = '{RunStatus.FAILED}' {fresh} {newest} LIMIT {failed})",
        f"SELECT * FROM ({seek} AND status NOT IN ({_LIVE}) {fresh} {newest} LIMIT {closed})",
    ]
    drawn = (
        f"SELECT {_as_array('r', _RUN_COLUMNS, 'r.rowid')} FROM workflows AS w CROSS JOIN runs AS r "
        f"WHERE r.rowid IN ({' UNION '.join(picks)}) {only}"
    )
    flows = f"SELECT {_as_array('w', _FLOW_COLUMNS, 'w.rowid')} FROM workflows AS w WHERE 1 {only}"
    return (flows, asked), (drawn, (floor, floor, *asked))


def _rows_of(flows: list[list[Any]], held: list[list[Any]]) -> Rows:
    return Rows(
        runs={(row[0], row[1], row[2]): _stored(row, _RUN_COLUMNS) for row in held},
        workflows={(row[0], row[1]): _stored(row, _FLOW_COLUMNS) for row in flows},
    )


def _day(engine: Engine, now: float, names: Collection[str] | None) -> dict[str, dict[str, Any]]:
    """The `runCount` of each workflow with a run that began in the day to `now`, and the `failureShare` of those over,
    by its name, or only of those named in `names`: each count seeks its own index, so no run's status is tested."""
    if names is not None and not names:
        return {}
    return _day_of(*_answers(engine, _counting(now, names)))


def _counting(now: float, names: Collection[str] | None) -> _Ask:
    counts = ", ".join(
        f"(SELECT count(*) FROM runs INDEXED BY {index} WHERE instance = w.instance AND workflow = w.workflow "
        f"AND started_on >= ?{status}) AS {column}"
        for column, index, status in (
            ("began", "ix_runs_history", ""),
            ("failed", "ix_runs_failed", f" AND status = '{RunStatus.FAILED}'"),
            ("live", "ix_runs_unsettled", f" AND status IN ({_LIVE})"),
        )
    )
    sql = (
        "SELECT json_group_array(json_array(instance, workflow, began, failed, began - live)) FROM ("
        f"SELECT w.instance, w.workflow, {counts} FROM workflows AS w WHERE 1 {_named(names)}) WHERE began > 0"
    )
    floor = _text_of(now - job_rows.WINDOW_S)
    return sql, (floor, floor, floor, *(names or ()))


def _day_of(counted: list[list[Any]]) -> dict[str, dict[str, Any]]:
    return {
        f"{instance}/{workflow}": {"runCount": began, "failureShare": failed / settled if settled else None}
        for instance, workflow, began, failed, settled in counted
    }


def _named(names: Collection[str] | None) -> str:
    """The SQL narrowing `workflows AS w` to `names`, one mark a name; empty for every workflow."""
    return "" if names is None else f"AND w.instance || '/' || w.workflow IN ({','.join('?' * len(names))})"


def stored_job_names(engine: Engine) -> list[str]:
    """Each workflow's `<instance>/<workflow>` name, in the order `stored_jobs` draws them, reading no run, as one row
    (`_answers`)."""
    with engine.connect() as db:
        return from_json(
            db.exec_driver_sql(
                "SELECT json_group_array(instance || '/' || workflow ORDER BY rowid) FROM workflows"
            ).scalar_one()
        )


def unsettled(engine: Engine, instance: str) -> dict[tuple[str, str], float | None]:
    """The start of each run of `instance` the Run read model holds as not over, by its `(workflow, run_id)`."""
    marks = ",".join("?" * len(UNSETTLED))
    columns = ("workflow", "run_id", "started_on")
    with engine.connect() as db:
        found = db.exec_driver_sql(
            f"SELECT {', '.join(columns)} FROM runs WHERE instance = ? AND status IN ({marks})",
            (instance, *sorted(UNSETTLED)),
        )
        return {(row[0], row[1]): _stored(row, columns)["started_on"] for row in found}


#: The statuses of a run that is not over, spelled out for the planner to match `ix_runs_unsettled`.
_LIVE = ",".join(f"'{status}'" for status in sorted(UNSETTLED))
_NO_RUN = {"runCount": 0, "failureShare": None}
#: Each workflow's runs that began since the one mark: a seek of `ix_runs_history` a workflow.
_BEGAN = (
    "FROM workflows AS w CROSS JOIN runs AS r INDEXED BY ix_runs_history "
    "ON r.instance = w.instance AND r.workflow = w.workflow AND r.started_on >= ? WHERE 1"
)


def _lasted(names: Collection[str]) -> str:
    """The SQL of how long each run of each of `names` that began since the first mark and ended lasted, a row a workflow
    (a Julian day is a day to the microsecond; the seconds are rounded to the millisecond)."""
    return (
        "SELECT w.instance || '/' || w.workflow, "
        "json_group_array(round((julianday(r.finished_on) - julianday(r.started_on)) * 86400.0, 3)) "
        f"{_BEGAN} AND r.finished_on IS NOT NULL {_named(names)} GROUP BY w.instance, w.workflow"
    )


_RUN_COLUMNS = [
    "instance", "workflow", "run_id", "status", "started_on", "finished_on", "task", "pr", "commit_sha", "attempt",
    "failure", "url", "raw", "params", "steps",
]  # fmt: skip
_FLOW_COLUMNS = ["instance", "workflow", "schedule", "pool", "rerun", "start_url"]
_JSON = frozenset({"params", "steps", "schedule", "rerun"})
_TIMES = frozenset({"started_on", "finished_on"})


def _as_array(table: str, columns: Sequence[str], order: str) -> str:
    """The SQL of one JSON array holding each row of `table` as an array of `columns`, in `order`, a JSON column
    as the value it holds, so one decode of the answer reads it."""
    values = ", ".join(f"json({table}.{column})" if column in _JSON else f"{table}.{column}" for column in columns)
    return f"json_group_array(json_array({values}) ORDER BY {order})"


def _text_of(at: float) -> str:
    """`at` as the database holds a time (`UtcDateTime`)."""
    return datetime.fromtimestamp(at, UTC).strftime("%Y-%m-%d %H:%M:%S.%f")


def _stored(row: Sequence[Any], columns: Sequence[str]) -> dict[str, Any]:
    """A row of `_as_array` as the fold holds it: without its key, a time as epoch seconds."""
    held: dict[str, Any] = {}
    for column, value in zip(columns, row, strict=True):
        if column in ("instance", "workflow", "run_id") or value is None:
            held[column] = value
        elif column in _TIMES:
            held[column] = datetime.fromisoformat(value).replace(tzinfo=UTC).timestamp()
        else:
            held[column] = value
    return {column: held[column] for column in columns if column not in ("instance", "workflow", "run_id")}


def _row(found: Mapping[str, Any], names: tuple[str, ...]) -> dict[str, Any]:
    """A stored row as the fold holds it: without its id and key, a time as epoch seconds."""
    return {
        column: value.timestamp() if column in _TIMES and value is not None else value
        for column, value in found.items()
        if column not in ("id", *names)
    }


def _id(*key: str) -> str:
    parts = [str(part) for part in key]
    # A run id's own `/` must not read as a separator: workflow `a/b` run `c` is not workflow `a` run `b/c`.
    parts[2:] = [run_id.replace("/", "\0") for run_id in parts[2:]]
    return str(uuid.uuid5(uuid.NAMESPACE_URL, "/".join(parts)))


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
