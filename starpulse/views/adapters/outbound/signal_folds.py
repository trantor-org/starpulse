"""The analytics views' per-session folds, read from `signal_folds`, and the worker that counts them into the
skill-cost series.

Ingest writes the folds (`flow_metrics.adapters.outbound.session_ledger`), so nothing here folds a signal: `window` and
`changed` read the stored results, and `catch_up` follows the sessions whose `cost` and `calls` folds were rewritten past
its cursor (`CURSOR`, a revision of the folds' counter). It adds what each grew since the one last counted (the session's
`counted` and `counted_calls` rows) to the `skill_cost` series.
"""

import json
import logging
import time
from collections.abc import Callable, Collection, Iterable, Mapping
from typing import Any

from pydantic_core import from_json
from sqlalchemy import Connection, String, and_, bindparam, func, select, text, type_coerce
from sqlalchemy.dialects import sqlite

from starpulse.event_log.event_log import EventLog
from starpulse.event_log.table_registry import is_stamped
from starpulse.event_log.tables import settings, signal_folds, task_phase_spend, task_sessions
from starpulse.event_log.signals import setting
from starpulse.event_log.wake import StopEvent
from starpulse.flow_metrics.adapters.outbound.session_ledger import REVISION, VIEWS, folded_past, whole_spend
from starpulse.flow_metrics.model import cells, spend
from starpulse.flow_metrics.model.steps import session_increase
from starpulse.views.adapters.outbound import skill_cost, task_spend

__all__ = ["CURSOR", "VIEWS", "SignalFolds", "changed"]

log = logging.getLogger(__name__)

#: The settings key holding the revision every fold at or below it has been counted into the skill-cost series.
CURSOR = "skill_cost_cursor"
_COUNTED = "counted"
_COUNTED_CALLS = "counted_calls"
_LINKED = task_sessions.join(
    signal_folds,
    and_(
        signal_folds.c.view == "spend",
        signal_folds.c.harness == task_sessions.c.harness,
        signal_folds.c.session == task_sessions.c.session,
    ),
)
_OWN = (
    select(
        signal_folds.c.first_at, type_coerce(signal_folds.c.result, String).label("result")
    )  # decoded by `from_json`
    .select_from(_LINKED)
    .where(task_sessions.c.task == bindparam("task"), signal_folds.c.last_at >= bindparam("floor"))
    .order_by(task_sessions.c.harness, task_sessions.c.session)
)
#: Whether a session naming the task began before the floor or is not yet summed into its stored phase rows: without
#: one those rows are what its folds sum to in the window, and no fold is read or decoded.
_UNSTORED = text(
    "SELECT EXISTS (SELECT 1 FROM task_sessions AS s"
    # CROSS JOIN fixes the order: from the task's sessions, never a walk of every spend fold by `view`
    " CROSS JOIN signal_folds AS f ON f.view = 'spend' AND f.harness = s.harness AND f.session = s.session"
    " WHERE s.task = :task AND (f.first_at < :floor OR f.folded_through > :cursor))"
)
_CURSOR = select(settings.c.value).where(settings.c.key == task_spend.CURSOR)
_ROWS = select(task_phase_spend.c.phase, task_phase_spend.c.row).where(task_phase_spend.c.task == bindparam("task"))
#: Run on the driver's own cursor on each modal open, from the peers index alone: the tasks with a row in the window,
#: then the window's rows of those among them in the asked task's cell. Each is one JSON array: the driver drops
#: Python's lock around every row it steps, so beside other threads thousands of rows wait thousands of times
_WINDOW_TASKS = "SELECT json_group_array(DISTINCT task) FROM task_phase_spend WHERE last_at >= :floor"
_PEERS = (
    "SELECT json_group_array(json_array(task, phase, profile, json(printf('%!.17g', wte))))"  # 17 digits: wte whole
    " FROM task_phase_spend"
    " WHERE last_at >= :floor AND task IN (SELECT value FROM json_each(:members))"
)
_WINDOW = (
    text(
        "SELECT view, harness, session, first_at, result FROM signal_folds"
        " INDEXED BY ix_signal_folds_last_at"  # SQLAlchemy's SQLite dialect renders no table hint
        " WHERE view IN :views AND last_at >= :floor ORDER BY first_at, harness, session"
    )
    .bindparams(bindparam("views", expanding=True))
    .columns(
        signal_folds.c.view,
        signal_folds.c.harness,
        signal_folds.c.session,
        signal_folds.c.first_at,
        signal_folds.c.result,
    )
)


def changed(events: EventLog, after: int, views: Iterable[str], since: float = 0.0) -> tuple[int, dict[str, list[Any]]]:
    """The per-session results of the `views` for each session an export advanced past the revision `after` (and with a
    signal at or after `since`), oldest first, with the revision to pass as `after` next time.

    A revision is taken and committed with its fold under one write lock, so a mark taken from this never skips a
    session; a session an export advanced again comes back."""
    through = events.setting(REVISION) or 0
    wanted = tuple(views)
    query = (
        select(signal_folds.c.view, signal_folds.c.result)
        .where(
            signal_folds.c.view.in_(wanted),
            signal_folds.c.folded_through > after,
            signal_folds.c.folded_through <= through,
            signal_folds.c.last_at >= since,
        )
        .order_by(signal_folds.c.first_at, signal_folds.c.harness, signal_folds.c.session)
    )
    answer: dict[str, list[Any]] = {view: [] for view in wanted}
    with events.engine.connect() as db:
        for view, result in db.execute(query):
            answer[view].append(result)
        if "spend" in answer:
            answer["spend"] = whole_spend(db, answer["spend"])
    return through, answer


def _inside(view: str, result: Any, since: float) -> Any:
    """`result` of a session that began before `since`, a `spend` result's steps cut to those at or after it; the other
    views' results hold no step, so they are whole."""
    if view == "spend":
        return {**result, "steps": [step for step in result["steps"] if step["at"] >= since]}
    return result


#: How long the oldest signal's time answers reads, in seconds: a fold only ever moves it earlier.
PEER_TTL_S = 30.0


class SignalFolds:
    """Reads the sessions' stored folds by window, and counts their cost into the skill-cost series."""

    def __init__(
        self,
        events: EventLog,
        titled: Callable[[set[str]], Mapping[str, Mapping[str, Any]]] | None = None,
        clock: Callable[[], float] = time.monotonic,
        in_cell: Callable[[tuple[str, int], Collection[str]], Mapping[str, Mapping[str, Any]]] | None = None,
    ) -> None:
        self._titled = titled  # the board's tasks, by id; without it nothing is counted
        self._events = events
        self._engine = events.engine
        self._clock = clock
        self._in_cell = in_cell or (
            lambda *_: {}
        )  # the board's tasks, of those with rows, in a (kind, size) cell, by id
        self._oldest: tuple[float, float] | None = None  # (read at, the oldest signal's time)

    def window(self, since: float, views: Iterable[str] = VIEWS) -> dict[str, list[Any]]:
        """The per-session results of the `views` for the sessions that have a signal at or after `since`, oldest
        first, to combine; no other view's rows are read. A session that began before `since` keeps the steps of its
        `spend` fold from `since` on, and the cost and calls of all its steps. The read names the `last_at` index: left to itself SQLite
        walks the whole primary-key range of each view (every session ever folded) to test `last_at`."""
        wanted = tuple(views)
        answer: dict[str, list[Any]] = {view: [] for view in wanted}
        with self._engine.connect() as db:
            rows = db.execute(_WINDOW, {"views": wanted, "floor": since}).all()
            spends = iter(whole_spend(db, [row.result for row in rows if row.view == "spend"]))
        for row in rows:
            result = next(spends) if row.view == "spend" else row.result
            answer[row.view].append(_inside(row.view, result, since) if row.first_at < since else result)
        return answer

    def task_spend(
        self, task: str, since: float
    ) -> (
        tuple[
            dict[tuple[str, str], dict[str, Any]],
            dict[tuple[str, str], tuple[str, float]],
            Mapping[str, Mapping[str, Any]],
        ]
        | None
    ):
        """`task`'s phase rows (`spend.phase_rows`) over its sessions' spend folds with a signal at or after `since`, cut
        as `window` cuts them, the phase rows with a step in that window of the tasks in its (kind, size) cell (a batch umbrella's, each member's cell),
        as `spend.task_spend` weighs `task` against them, and the board's labels of those tasks and `task`; None while
        the task_spend family is being refolded. A peer's row is its spend over all its sessions, so a task that began
        before `since` weighs in whole. The tasks with a row in the window are read by index and the board's `in_cell` says
        which of them are in the cell, each call; only those tasks' rows are read, and no archived task of the cell is looked at. Without a board (`titled`,
        `in_cell`), no task has a cell and no peers.

        While the window cuts none of `task`'s sessions and the family has summed each one's fold, its own rows are the
        family's stored ones; else they are summed from its folds."""
        titled = self._titled or (lambda _: {})
        with self._engine.connect() as db:
            if not is_stamped(db, task_spend.FAMILY, task_spend.STAMP):
                return None
            cursor = db.execute(_CURSOR).scalar() or 0
            if not db.execute(_UNSTORED, {"task": task, "floor": since, "cursor": cursor}).scalar():
                rows = {(task, phase): row for phase, row in db.execute(_ROWS, {"task": task})}
            else:
                own = [
                    (row.first_at, from_json(row.result)) for row in db.execute(_OWN, {"task": task, "floor": since})
                ]
                folds = [
                    _inside("spend", fold, since) if first_at < since else fold
                    for (first_at, _), fold in zip(own, whole_spend(db, [fold for _, fold in own]))
                ]
                rows = {key: row for key, row in spend.phase_rows(folds).items() if key[0] == task}
            among = from_json(db.connection.execute(_WINDOW_TASKS, {"floor": since}).fetchone()[0])
            mine = titled({task})
            weighed: dict[tuple[str, str], tuple[str, float]] = {}
            peers: dict[str, Mapping[str, Any]] = {}
            for cell in {cell for cell in cells.norm_cells(mine, task) if cell is not None}:
                peers |= (members := self._in_cell(cell, among))
                bound = {"floor": since, "members": json.dumps(list(members))}
                found = from_json(db.connection.execute(_PEERS, bound).fetchone()[0])
                weighed |= {(peer, phase): (profile, wte) for peer, phase, profile, wte in found}
        return rows, weighed, {**peers, **mine}

    def oldest(self) -> float | None:
        """The time of the oldest folded signal, None when nothing is folded: the history the views can answer. A
        signal is found for `PEER_TTL_S` seconds, since a fold only ever moves it earlier."""
        held = self._oldest
        if held is not None and self._clock() - held[0] <= PEER_TTL_S:
            return held[1]
        with self._engine.connect() as db:
            found = db.execute(select(func.min(signal_folds.c.first_at))).scalar_one()
        self._oldest = None if found is None else (self._clock(), found)
        return found

    def catch_up(self) -> int:
        """Count the cost and calls of each session an export advanced past the cursor, and return how many folds that was.

        Each adds the growth of its `cost` fold to the skill series and of its `calls` fold to the session series over
        the one counted before it, and keeps the fold it counted. The cursor moves to the revision read before the
        sessions, so a session an export advanced during the pass is the next pass's. Raises when the database does."""
        if self._titled is None:
            return 0
        cursor = self._events.setting(CURSOR) or 0
        through = self._events.setting(REVISION) or 0
        if through <= cursor:
            return 0
        columns = ("harness", "session", "first_at", "last_at", "folded_through", "result")
        with self._engine.connect() as db:
            rows = db.execute(folded_past("cost", cursor, through, *columns)).all()
            calls = db.execute(folded_past("calls", cursor, through, *columns)).all()
        if not rows and not calls:  # no fold moved: the cursor stays, and the rescan reads nothing
            return 0
        tasks = self._titled({cost["task"] for row in rows for cost in row.result}) if rows else {}
        for view, moved in ((_COUNTED, rows), (_COUNTED_CALLS, calls)):
            for row in moved:
                with self._engine.begin() as db:
                    before = self._counted(db, view, row)
                    if view == _COUNTED:
                        skill_cost.add(cells.cost_increase(before or [], row.result, tasks))
                    else:
                        skill_cost.add_session(*session_increase(before, row.result))
                    self._keep(db, view, row)
        self._events.set_setting(CURSOR, through)
        self._events.put_state(skill_cost.STATE, skill_cost.exposition())
        return len(rows) + len(calls)

    @staticmethod
    def _counted(db: Connection, view: str, row: Any) -> Any:
        return db.execute(
            select(signal_folds.c.result).where(
                signal_folds.c.view == view,
                signal_folds.c.harness == row.harness,
                signal_folds.c.session == row.session,
            )
        ).scalar()

    @staticmethod
    def _keep(db: Connection, view: str, row: Any) -> None:
        kept = sqlite.insert(signal_folds).values(
            view=view,
            harness=row.harness,
            session=row.session,
            first_at=row.first_at,
            last_at=row.last_at,
            folded_through=row.folded_through,
            result=row.result,
        )
        db.execute(
            kept.on_conflict_do_update(
                index_elements=["view", "harness", "session"],
                set_={"folded_through": kept.excluded.folded_through, "result": kept.excluded.result},
            )
        )

    def follow(self, stop: StopEvent) -> None:
        """Run `catch_up` each time another process moves the signal revision, until `stop` is set."""
        self._events.run_on_wake(stop, self.catch_up, "skill cost catch-up failed", setting(REVISION))
