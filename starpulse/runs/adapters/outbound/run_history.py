"""The Run History and the Run read model folded from it.

`record` appends an entry to the history, folds it onto `runs` and `workflows`, and publishes it to `runs:events` in one
transaction: all three happen or none does, so the stream never holds an entry the history lacks, and `refold` rebuilds
the read model from the history alone, reading no stream. `record` and `import_report` are named writes: the store's
writer makes them (`runs/write_rules`), and a process that routes to none here, folding through the same crate. The read
model is read in `runs/application/queries/stored_jobs.py`.
"""

import json
import logging
import uuid
from collections.abc import Mapping
from functools import cache
from typing import TYPE_CHECKING, Any, ClassVar

from sqlalchemy import Connection, Engine, Select, bindparam, delete, func, select
from sqlalchemy.dialects import sqlite
from sqlalchemy.dialects.sqlite import Insert

from starpulse.event_log.log.event_log import queue_event
from starpulse.event_log.schema.tables import run_history, runs, workflows
from starpulse.event_log.state.bucket import Bucket
from starpulse.event_log.writer.client import write
from starpulse.event_log.writer.writes import Write
from starpulse.runs.application.queries.stored_jobs import TIMES
from starpulse.runs.model import job_rows, run_events
from starpulse.runs.model.rows import Rows, fold

if TYPE_CHECKING:
    from starpulse.event_log.log.event_log import EventLog

__all__ = ["import_report", "import_state", "record", "refold"]

logger = logging.getLogger(__name__)

_RUN_KEY = ("instance", "workflow", "run_id")
_FLOW_KEY = ("instance", "workflow")
#: The keys under which a worker kept each instance's report in the `state` bucket, before the history held its workflows.
_LEGACY = "runs."
#: The event ids of an instance's imported report are `import:<instance>:<n>`, the first being `:0`.
_IMPORT = "import:"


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


def _row(found: Mapping[str, Any], names: tuple[str, ...]) -> dict[str, Any]:
    """A stored row as the fold holds it: without its id and key, a time as epoch seconds."""
    return {
        column: value.timestamp() if column in TIMES and value is not None else value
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
