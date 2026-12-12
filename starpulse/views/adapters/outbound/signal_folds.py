"""The skill-cost series counted as each session ledger advances, and a task's spend read from its Stays' running totals.

`counting` is what a `SessionLedger` calls once a fold is written: it adds what the session's `cost` and `calls` results
gained to the skill series (`skill_cost`), then keeps the exposition in the log for the Page API to relay. The ledger
holds what it counted, so an export folds into the series once whatever the order it is delivered in.
"""

from collections.abc import Callable, Collection, Mapping
from typing import Any

from sqlalchemy import bindparam, select

from starpulse.event_log.event_log import EventLog
from starpulse.event_log.readmodel import task_uuid
from starpulse.event_log.tables import BOARD_MACHINE, machine_events
from starpulse.flow_metrics.adapters.outbound import stays
from starpulse.flow_metrics.adapters.outbound.session_ledger import Counting
from starpulse.flow_metrics.model import cells, spend
from starpulse.flow_metrics.model.steps import session_increase
from starpulse.views.adapters.outbound import skill_cost

__all__ = ["SignalFolds", "counting"]

#: The key of each task that entered a board state since `since`.
_RECENT = (
    select(task_uuid.key_of(machine_events.c.task_id))
    .where(
        machine_events.c.machine == BOARD_MACHINE,
        machine_events.c.task_id.is_not(None),
        machine_events.c.state.is_not(None),
        machine_events.c.occurred_at >= bindparam("since"),
    )
    .distinct()
)


def counting(events: EventLog, titled: Callable[[set[str]], Mapping[str, Mapping[str, Any]]]) -> Counting:
    """What a `SessionLedger` calls to add a fold's growth to the skill series, as the board's tasks (`titled`) name the
    cells of the tasks it charged."""

    def count(
        before: list[dict[str, Any]],
        after: list[dict[str, Any]],
        before_calls: dict[str, Any] | None,
        after_calls: dict[str, Any],
    ) -> None:
        tasks = titled({cost["task"] for cost in after}) if after else {}
        skill_cost.add(cells.cost_increase(before, after, tasks))
        skill_cost.add_session(*session_increase(before_calls, after_calls))
        events.put_state(skill_cost.STATE, skill_cost.exposition())

    return count


class SignalFolds:
    """Reads a task's spend from its Stays."""

    def __init__(
        self,
        events: EventLog,
        titled: Callable[[set[str]], Mapping[str, Mapping[str, Any]]] | None = None,
        in_cell: Callable[[tuple[str, int], Collection[str]], Mapping[str, Mapping[str, Any]]] | None = None,
        phase_machine: str | None = None,
    ) -> None:
        self._phase_machine = (
            phase_machine  # the machine whose states are a task's phases (`spend.phases`); none: no phase rows
        )
        self._titled = titled  # the board's tasks, by id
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
        own = spend.phases(stays.of_tasks(self._engine, [task], live=True)[task], self._phase_machine)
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
            weighed |= {
                (peer, phase): (row["profile"], row["wte"])
                for phase, row in spend.phases(held, self._phase_machine).items()
            }
        return rows, weighed, {**peers, **mine}
