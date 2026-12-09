"""The analytics views' per-session folds, read from `signal_folds`, the worker that counts them into the
skill-cost series, and a task's spend read from its Stays' running totals.

Ingest writes the folds (`flow_metrics.adapters.outbound.session_ledger`), so nothing here folds a signal: `changed`
reads the stored results, and `catch_up` follows the sessions whose `cost` and `calls` folds were rewritten past
its cursor (`CURSOR`, a revision of the folds' counter). It adds what each grew since the one last counted (the session's
`counted` and `counted_calls` rows) to the `skill_cost` series.
"""

import logging
from collections.abc import Callable, Collection, Iterable, Mapping
from typing import Any

from sqlalchemy import Connection, bindparam, select
from sqlalchemy.dialects import sqlite

from starpulse.event_log.event_log import EventLog
from starpulse.event_log.readmodel import task_uuid
from starpulse.event_log.signals import checkpoint
from starpulse.event_log.tables import signal_folds
from starpulse.event_log.tables import stays as stays_table
from starpulse.event_log.wake import StopEvent
from starpulse.flow_metrics.adapters.outbound import stays
from starpulse.flow_metrics.adapters.outbound.session_ledger import REVISION, VIEWS, folded_past
from starpulse.flow_metrics.model import cells, spend
from starpulse.flow_metrics.model.steps import session_increase
from starpulse.views.adapters.outbound import skill_cost

__all__ = ["CURSOR", "VIEWS", "SignalFolds", "changed"]

log = logging.getLogger(__name__)

#: The settings key holding the revision every fold at or below it has been counted into the skill-cost series.
CURSOR = "signal-folds:skill-cost"
_COUNTED = "counted"
_COUNTED_CALLS = "counted_calls"
#: The key of each task that entered a board state since `since`.
_RECENT = (
    select(task_uuid.key_of(stays_table.c.task_id))
    .where(stays_table.c.machine == "board", stays_table.c.entered_at >= bindparam("since"))
    .distinct()
)


def changed(events: EventLog, after: int, views: Iterable[str], since: float = 0.0) -> tuple[int, dict[str, list[Any]]]:
    """The per-session results of the `views` for each session an export advanced past the revision `after` (and with a
    signal at or after `since`), oldest first, with the revision to pass as `after` next time.

    A revision is taken and committed with its fold under one write lock, so a mark taken from this never skips a
    session; a session an export advanced again comes back."""
    through = events.checkpoints.load(REVISION)[0] or 0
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
    return through, answer


class SignalFolds:
    """Counts the sessions' stored cost into the skill-cost series, and reads a task's spend from its Stays."""

    def __init__(
        self,
        events: EventLog,
        titled: Callable[[set[str]], Mapping[str, Mapping[str, Any]]] | None = None,
        in_cell: Callable[[tuple[str, int], Collection[str]], Mapping[str, Mapping[str, Any]]] | None = None,
    ) -> None:
        self._titled = titled  # the board's tasks, by id; without it nothing is counted
        self._events = events
        self._engine = events.engine
        self._in_cell = in_cell or (
            lambda *_: {}
        )  # the board's tasks, of those with rows, in a (kind, size) cell, by id

    def task_spend(
        self, task: str, since: float
    ) -> tuple[
        dict[tuple[str, str], dict[str, Any]],
        dict[tuple[str, str], tuple[str, float]],
        Mapping[str, Mapping[str, Any]],
    ]:
        """`task`'s phase rows (`spend.phases`, read from its Stays' running totals), the phase rows of the tasks in its
        (kind, size) cell that entered a board state at or after `since` (a batch umbrella's, each member's cell), as
        `spend.task_spend` weighs `task` against them, and the board's labels of those tasks and `task`. A peer's row is
        its spend over all its Stays. The board's `in_cell` says which of the recent tasks are in the cell, each call;
        no archived task of the cell is looked at. Without a board (`titled`, `in_cell`), no task has a cell and no
        peers."""
        titled = self._titled or (lambda _: {})
        mine = titled({task})
        own = spend.phases(stays.of_tasks(self._engine, [task], live=True)[task])
        rows = {(task, phase): row for phase, row in own.items()}
        weighed: dict[tuple[str, str], tuple[str, float]] = {}
        peers: dict[str, Mapping[str, Any]] = {}
        cells_of = {cell for cell in cells.norm_cells(mine, task) if cell is not None}
        if cells_of:
            with self._engine.connect() as db:
                among = db.execute(_RECENT, {"since": since}).scalars().all()
            for cell in cells_of:
                peers |= self._in_cell(cell, among)
        for peer, held in stays.of_tasks(self._engine, list(peers), live=True).items():
            weighed |= {(peer, phase): (row["profile"], row["wte"]) for phase, row in spend.phases(held).items()}
        return rows, weighed, {**peers, **mine}

    def catch_up(self) -> int:
        """Count the cost and calls of each session an export advanced past the cursor, and return how many folds that was.

        Each adds the growth of its `cost` fold to the skill series and of its `calls` fold to the session series over
        the one counted before it, and keeps the fold it counted. The cursor moves to the revision read before the
        sessions, so a session an export advanced during the pass is the next pass's. Raises when the database does."""
        if self._titled is None:
            return 0
        cursor = self._events.checkpoints.load(CURSOR)[0] or 0
        through = self._events.checkpoints.load(REVISION)[0] or 0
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
        self._events.checkpoints.save(CURSOR, through)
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
        self._events.run_on_wake(stop, self.catch_up, "skill cost catch-up failed", checkpoint(REVISION))
