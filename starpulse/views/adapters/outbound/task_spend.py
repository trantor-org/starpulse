"""The task_spend family: each task's sessions and its spend per phase, derived from the `spend` fold rows, so one
task's spend reads the folds of the sessions naming it and its peers' phase rows rather than every fold of the window.

`TaskSpend.catch_up` follows the spend folds rewritten past its cursor (`CURSOR`), as `SignalFolds.catch_up` follows the
cost folds. It links each such session to the tasks it names (`spend.named`) and recomputes, from all of a task's
sessions, the phase rows of every task the session named before or names now. It works `SLICE` folds at a time, each
slice committed with its cursor, so what it holds does not grow with the folds it follows. The stamp covers the tables'
definition and the source that computes them, so an edit to either empties the tables and refolds every spend fold; a
refold cut off resumes past the last slice it committed.
"""

import hashlib
import time
from pathlib import Path
from typing import Any

from sqlalchemy import Connection, bindparam, delete, insert, select
from sqlalchemy.dialects import sqlite

from starpulse.event_log.event_log import EventLog
from starpulse.event_log.table_registry import clear_stamp, definition, is_stamped, stamp_of, swap, write_stamp
from starpulse.event_log.tables import settings, signal_folds, task_phase_spend, task_sessions
from starpulse.event_log.signals import setting
from starpulse.event_log.wake import StopEvent
from starpulse.flow_metrics.adapters.outbound.session_ledger import REVISION, folded_past, whole_spend
from starpulse.flow_metrics.model import spend

__all__ = ["CURSOR", "FAMILY", "STAMP", "TaskSpend"]

#: The settings key holding the revision every spend fold at or below it is linked and summed at.
CURSOR = "task_spend_cursor"
FAMILY = "task_spend"
#: The spend folds one transaction of `TaskSpend.catch_up` links and sums, which bounds what the pass holds.
SLICE = 64
_TABLES = (task_sessions, task_phase_spend)
STAMP = stamp_of(
    definition(_TABLES), *(hashlib.sha256(Path(path).read_bytes()).hexdigest() for path in (spend.__file__, __file__))
)
#: The stamp the family holds while its refold under `STAMP` is partway: no reader takes it for folded.
_REFOLDING = f"refolding:{STAMP}"
_FOLD = select(signal_folds.c.result).where(
    signal_folds.c.view == "spend",
    signal_folds.c.harness == bindparam("harness"),
    signal_folds.c.session == bindparam("session"),
)


def _sessions_of(db: Connection, task: str) -> set[tuple[str, str]]:
    found = db.execute(select(task_sessions.c.harness, task_sessions.c.session).where(task_sessions.c.task == task))
    return {(row.harness, row.session) for row in found}


def _phases_of(
    db: Connection, task: str, sessions: set[tuple[str, str]], read: dict[tuple[str, str], Any]
) -> list[dict[str, Any]]:
    ordered = sorted(sessions)
    unread = [db.execute(_FOLD, {"harness": h, "session": s}).scalar_one() for h, s in ordered if (h, s) not in read]
    fetched = iter(whole_spend(db, unread))
    folds = [read[key] if key in read else next(fetched) for key in ordered]
    return [
        {
            "task": task,
            "phase": phase,
            "profile": row["profile"],
            "wte": row["wte"],
            "last_at": row["last_at"],
            "row": {**row, "models": sorted(row["models"])},
        }
        for (of, phase), row in spend.phase_rows(folds).items()
        if of == task
    ]


def _keep_cursor(db: Connection, revision: int) -> None:
    now = time.time()
    kept = sqlite.insert(settings).values(key=CURSOR, value=revision, updated_at=now)
    db.execute(
        kept.on_conflict_do_update(index_elements=[settings.c.key], set_={"value": revision, "updated_at": now})
    )


class TaskSpend:
    """Keeps the task_spend family in step with the spend folds."""

    def __init__(self, events: EventLog) -> None:
        self._events = events

    def catch_up(self) -> int:
        """Relink and resum each session whose spend fold was rewritten past the cursor, and return how many that was.

        An unstamped family is emptied and refolds from revision 0, or resumes at the cursor when its refold under this
        stamp was cut off; it is stamped with the last slice. Each slice's links, phase rows and cursor are written in
        one transaction; the pass ends at the revision read before the folds, so a fold rewritten during it is the next
        pass's. Raises when the database does."""
        engine = self._events.engine
        with engine.connect() as db:
            stamped = is_stamped(db, FAMILY, STAMP)
            started = stamped or is_stamped(db, FAMILY, _REFOLDING)
        if not started:
            with engine.begin() as db:
                swap(db, FAMILY, _TABLES)
                write_stamp(db, FAMILY, _REFOLDING)
                _keep_cursor(db, 0)
        cursor = self._events.setting(CURSOR) or 0
        through = self._events.setting(REVISION) or 0
        if stamped and through <= cursor:
            return 0
        count = 0
        while True:
            with engine.connect() as db:
                nth = folded_past("spend", cursor, through, "folded_through").offset(SLICE - 1).limit(1)
                full = db.execute(nth).scalar()
            end = through if full is None else full
            count += self._sum_slice(cursor, end, stamped, stamps=not stamped and full is None)
            if full is None:
                return count
            cursor = end

    def _sum_slice(self, cursor: int, end: int, stamped: bool, *, stamps: bool) -> int:
        engine = self._events.engine
        with engine.connect() as db:
            rows = db.execute(folded_past("spend", cursor, end, "harness", "session", "result")).all()
            read = dict(zip(((row.harness, row.session) for row in rows), whole_spend(db, [row.result for row in rows])))
            changed = {key: spend.named(result) for key, result in read.items()}
            linked: dict[str, set[tuple[str, str]]] = {}
            for (harness, session), tasks in changed.items():
                before = db.execute(
                    select(task_sessions.c.task).where(
                        task_sessions.c.harness == harness, task_sessions.c.session == session
                    )
                ).scalars()
                for task in {*before, *tasks}:
                    if task not in linked:
                        linked[task] = _sessions_of(db, task) - changed.keys()
                    if task in tasks:
                        linked[task].add((harness, session))
            phases = [row for task, sessions in linked.items() for row in _phases_of(db, task, sessions, read)]
        if stamped and not changed:  # no spend fold moved: the cursor stays, and the rescan reads nothing
            return 0
        with engine.begin() as db:
            if changed:
                db.execute(
                    delete(task_sessions).where(
                        task_sessions.c.harness == bindparam("h"), task_sessions.c.session == bindparam("s")
                    ),
                    [{"h": h, "s": s} for h, s in changed],
                )
            links = [{"task": t, "harness": h, "session": s} for (h, s), tasks in changed.items() for t in tasks]
            if links:
                db.execute(insert(task_sessions), links)
            if linked:
                db.execute(
                    delete(task_phase_spend).where(task_phase_spend.c.task == bindparam("t")),
                    [{"t": task} for task in linked],
                )
            if phases:
                db.execute(insert(task_phase_spend), phases)
            _keep_cursor(db, end)
            if stamps:
                clear_stamp(db, FAMILY)
                write_stamp(db, FAMILY, STAMP)
        return len(changed)

    def follow(self, stop: StopEvent) -> None:
        """Run `catch_up` each time another process moves the signal revision, until `stop` is set."""
        self._events.run_on_wake(stop, self.catch_up, "task spend catch-up failed", setting(REVISION))
