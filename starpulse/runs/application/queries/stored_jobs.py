"""The jobs as the Run read model holds them: each workflow with the runs a job draws, read per request."""

from collections.abc import Collection, Sequence
from datetime import UTC, datetime
from typing import Any

from pydantic_core import from_json
from sqlalchemy import Engine

from starpulse.contracts.values.store_values import RunStatus
from starpulse.runs.model import job_rows
from starpulse.runs.model.rows import UNSETTLED, Rows

__all__ = [
    "TIMES",
    "job_list",
    "listed_jobs",
    "stored_bodies",
    "stored_job",
    "stored_job_names",
    "stored_jobs",
    "unsettled",
]

#: A statement answering one JSON text, and the values of its marks.
type _Ask = tuple[str, tuple[Any, ...]]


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
    "failure", "url", "raw", "params", "steps", "id",
]  # fmt: skip
_FLOW_COLUMNS = ["instance", "workflow", "schedule", "pool", "rerun", "start_url", "id"]
_JSON = frozenset({"params", "steps", "schedule", "rerun"})
#: The columns of a run that hold a time, which the fold holds as epoch seconds.
TIMES = frozenset({"started_on", "finished_on"})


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
        elif column in TIMES:
            held[column] = datetime.fromisoformat(value).replace(tzinfo=UTC).timestamp()
        else:
            held[column] = value
    return {column: held[column] for column in columns if column not in ("instance", "workflow", "run_id")}
