"""The sessions' folds as the event log keeps them: `starpulse_signal_folds`, advanced one export at a time.

A session has four rows there: its `ledger` (`flow_metrics.model.ledger`'s state, the one the next export reads), the
`cost` and `spend` results the views combine, and `calls`, the totals the session series count
(`flow_metrics.model.steps.session_totals`), rewritten together with each export that touches it. No per-step result is
stored. Each rewrite carries a new revision in `folded_through`, taken from one counter in the settings under the same write lock
(`BEGIN IMMEDIATE`, which also orders two receivers that name one session), so a reader holding the revision it last saw
finds every session an export advanced since.

The lists of a fold that only grow are kept apart, in `starpulse_signal_fold_parts`, so a fold writes what it added
rather than rewriting them whole: the ledger's settled step rows (`ledger`) and its signals not yet settled (`tail`), and
the `spend` fold's settled steps. A part is the slice of such a list one fold added, under that fold's revision; the list
is its parts in revision order, then what the `signal_folds` row holds. A fold rewrites a part only to drop what left the
list or to change what a fold changed in place, as a session naming its first task names its settled steps'.

The same write stores the Trace of each case the export ended (`flow_metrics.model.traces`); `close` settles the whole
tail and writes the case still open, marked unfinished, when its session ends. It also adds each Model step
the export brought to its task's Stays (`flow_metrics.adapters.outbound.stays`), once: the `ledger` row keeps under
`given` the steps past its settle cut it already gave out, and under `pending` those no Stay took, so a later export
that names one gives it once.
"""

import json
import logging
import time
from collections import defaultdict
from collections.abc import Callable, Iterable
from itertools import chain
from typing import Any

from sqlalchemy import Connection, Select, delete, insert, select, text, update
from sqlalchemy.dialects import sqlite
from sqlalchemy.exc import SQLAlchemyError

from starpulse.contracts.adapters import TaskKeys
from starpulse.contracts.analytics import Analytics
from starpulse.contracts.signals import Signal
from starpulse.event_log import session_tasks
from starpulse.event_log.event_log import EventLog
from starpulse.event_log.tables import settings, signal_fold_parts, signal_folds
from starpulse.flow_metrics.adapters.outbound import stays, traces
from starpulse.flow_metrics.model import ledger
from starpulse.flow_metrics.model.steps import session_totals
from starpulse.flow_metrics.model.traces import cases_of

__all__ = ["LEDGER", "REVISION", "VIEWS", "SessionLedger", "folded_past", "whole_spend"]

log = logging.getLogger(__name__)

#: The settings key counting the writes of `starpulse_signal_folds`; the highest `folded_through` of any row.
REVISION = "signal_folds_revision"
#: The view that holds a session's ledger state, and the views its results are kept under.
LEDGER = "ledger"
VIEWS = ("calls", "cost", "spend")
#: The parts view holding the ledger's signals not yet settled.
TAIL = "tail"
_KEYS: dict[str, Callable[[dict[str, Any]], str]] = {
    TAIL: lambda signal: signal["key"],
    LEDGER: lambda row: row["step"]["key"],
    "spend": lambda step: step["key"],
}

_SETTLED = text(
    "SELECT harness, session, result FROM starpulse_signal_fold_parts WHERE view = 'spend' AND (harness, session) IN"
    " (SELECT json_extract(value, '$[0]'), json_extract(value, '$[1]') FROM json_each(:keys)) ORDER BY part"
).columns(signal_fold_parts.c.harness, signal_fold_parts.c.session, signal_fold_parts.c.result)


def whole_spend(db: Connection, folds: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """`folds`, `spend` results as their `signal_folds` rows hold them, each whole: its settled steps from its parts,
    then the steps the row holds."""
    if not folds:
        return folds
    settled: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for row in db.execute(_SETTLED, {"keys": json.dumps([[fold["harness"], fold["session"]] for fold in folds])}):
        settled[row.harness, row.session] += row.result
    return [{**fold, "steps": [*settled.get((fold["harness"], fold["session"]), ()), *fold["steps"]]} for fold in folds]


def _parts(db: Connection, harness: str, session: str) -> dict[str, dict[int, list[dict[str, Any]]]]:
    held: dict[str, dict[int, list[dict[str, Any]]]] = defaultdict(dict)
    found = db.execute(
        select(signal_fold_parts.c.view, signal_fold_parts.c.part, signal_fold_parts.c.result)
        .where(signal_fold_parts.c.harness == harness, signal_fold_parts.c.session == session)
        .order_by(signal_fold_parts.c.part)
    )
    for row in found:
        held[row.view][row.part] = row.result
    return held


def _store(
    db: Connection, view: str, harness: str, session: str, held: dict[int, list[dict[str, Any]]], items: list, part: int
) -> None:
    key, items = _KEYS[view], json.loads(json.dumps(items))  # compared with the parts as JSON reads them back
    new, placed = {key(item): item for item in items}, set()
    where = (signal_fold_parts.c.view == view, signal_fold_parts.c.harness == harness)
    for number, old in held.items():
        kept = [new[key(item)] for item in old if key(item) in new]
        placed.update(key(item) for item in kept)
        this = (*where, signal_fold_parts.c.session == session, signal_fold_parts.c.part == number)
        if not kept:
            db.execute(delete(signal_fold_parts).where(*this))
        elif kept != old:
            db.execute(update(signal_fold_parts).where(*this).values(result=kept))
    if fresh := [item for item in items if key(item) not in placed]:
        db.execute(
            insert(signal_fold_parts).values(view=view, harness=harness, session=session, part=part, result=fresh)
        )


def folded_past(view: str, cursor: int, through: int, *columns: str) -> Select:
    """The `view` folds written after revision `cursor` up to `through`, oldest first, read by the index on both."""
    return (
        select(*(signal_folds.c[name] for name in columns))
        .where(
            signal_folds.c.view == view,
            signal_folds.c.folded_through > cursor,
            signal_folds.c.folded_through <= through,
        )
        .order_by(signal_folds.c.folded_through)
    )


class SessionLedger:
    """Advances the folds of the sessions an export names, under one `keys` and `analytics`."""

    def __init__(self, events: EventLog, keys: TaskKeys | None, analytics: Analytics | None) -> None:
        self._engine = events.engine
        self._keys = keys
        self._analytics = analytics

    def apply(self, found: Iterable[Signal]) -> list[dict[str, Any]]:
        """Fold `found` into the folds of each session it names, adding each Model step new to them to its task's
        Stays; return the new steps no Stay takes, as they name no task. A session whose fold raises is logged and
        keeps its stored folds; a database error raises."""
        sessions: dict[tuple[str, str], list[Signal]] = defaultdict(list)
        for signal in found:
            sessions[signal.harness, signal.session].append(signal)
        untaken: list[dict[str, Any]] = []
        for (harness, session), batch in sessions.items():
            try:
                untaken += self._advance(harness, session, batch)
            except SQLAlchemyError:
                raise
            except Exception:
                log.exception("fold of %s session %s failed", harness, session)
        return untaken

    def last_claim(self, harness: str, session: str) -> tuple[str, float] | None:
        """The task the session last claimed and when, from its stored ledger, or None when it claimed none. Raises
        when the database does."""
        with self._engine.connect() as db:
            state = db.execute(
                select(signal_folds.c.result).where(
                    signal_folds.c.view == LEDGER, signal_folds.c.harness == harness, signal_folds.c.session == session
                )
            ).scalar()
        return ledger.last_claim(state)

    def close(self, harness: str, session: str) -> None:
        """Settle the whole tail of the session that ended and store the case it left open as an unfinished Trace. Raises
        when the database does."""
        self._advance(harness, session, [], ended=True)

    def _advance(self, harness: str, session: str, batch: list[Signal], ended: bool = False) -> list[dict[str, Any]]:
        with self._engine.connect() as db:
            db.exec_driver_sql("BEGIN IMMEDIATE")  # the read below and the write after it are one step of the session
            held = db.execute(
                select(signal_folds.c.first_at, signal_folds.c.last_at, signal_folds.c.result).where(
                    signal_folds.c.view == LEDGER, signal_folds.c.harness == harness, signal_folds.c.session == session
                )
            ).first()
            if ended and not held:
                return []
            parts = _parts(db, harness, session)
            # a copy, as `apply` changes rows in place and `_store` compares its result with the parts as stored
            state = held and {
                **held.result,
                "rows": json.loads(json.dumps([*chain(*parts[LEDGER].values()), *held.result.get("rows", ())])),
                "tail": [*chain(*parts[TAIL].values()), *held.result.get("tail", ())],
            }
            folded = ledger.apply(
                state, batch, self._keys, self._analytics, ended, bound=session_tasks.bound(db, harness, session)
            )
            finished = cases_of(folded.rows)
            current = finished.pop() if finished else None
            traces.write(db, harness, session, finished, unfinished=False)
            if ended and current:
                traces.write(db, harness, session, [current], unfinished=True)
            taken, untaken, given, pending = ledger.given(state, folded)
            stays.spend(db, taken)
            settled = folded.state["rows"]
            grown = {
                TAIL: folded.state["tail"],
                LEDGER: settled,
                "spend": ledger.spend_of(folded._replace(rows=settled), harness, session)["steps"],
            }
            results: dict[str, Any] = {
                LEDGER: {**folded.state, "rows": [], "tail": [], "given": given, "pending": pending},
                "calls": session_totals(ledger.steps_of(folded.rows)),
                "cost": ledger.cost_of(folded.rows),
                "spend": ledger.spend_of(folded._replace(rows=folded.rows[len(settled) :]), harness, session),
            }
            times = [s.time for s in batch]
            first_at = min([*times, held.first_at] if held else times)
            last_at = max([*times, held.last_at] if held else times)
            revision = (db.execute(select(settings.c.value).where(settings.c.key == REVISION)).scalar() or 0) + 1
            counter = sqlite.insert(settings).values(key=REVISION, value=revision, updated_at=time.time())
            db.execute(
                counter.on_conflict_do_update(
                    index_elements=[settings.c.key],
                    set_={"value": counter.excluded.value, "updated_at": counter.excluded.updated_at},
                )
            )
            db.execute(
                delete(signal_folds).where(
                    signal_folds.c.view.in_(results),
                    signal_folds.c.harness == harness,
                    signal_folds.c.session == session,
                )
            )
            db.execute(
                insert(signal_folds),
                [
                    {
                        "view": view,
                        "harness": harness,
                        "session": session,
                        "first_at": first_at,
                        "last_at": last_at,
                        "folded_through": revision,
                        "result": result,
                    }
                    for view, result in results.items()
                ],
            )
            for view, items in grown.items():
                _store(db, view, harness, session, parts[view], items, revision)
            db.commit()
        return untaken
