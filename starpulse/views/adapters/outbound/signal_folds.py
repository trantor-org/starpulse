"""The skill-cost series counted as each session ledger advances, and a task's spend read from its Stays' running totals.

The phases of a task's peers, which its norm is drawn over, are kept in the `state` bucket (`kept`) by `SpendNorm`, which
the `signal-folds` context runs: it recomputes only a task a new machine event or new spend names, so a read computes no
other task's Stays.

`counting` is what a `SessionLedger` calls once a fold is written: it adds what the session's `cost` and `calls` results
gained to the skill series (`skill_cost`), which reach the Page API's `/metrics` from this process in multiprocess mode.
The ledger holds what it counted, so an export folds into the series once whatever the order it is delivered in.
"""

import threading
from collections.abc import Callable, Collection, Mapping
from typing import Any

from sqlalchemy import and_, bindparam, case, func, literal_column, select

from starpulse.event_log import kept
from starpulse.event_log.bucket import Bucket
from starpulse.event_log.event_log import EventLog
from starpulse.event_log.readmodel import task_uuid
from starpulse.event_log.tables import BOARD_MACHINE, machine_events
from starpulse.event_log.wake import StopEvent
from starpulse.flow_metrics.adapters.outbound import stays
from starpulse.flow_metrics.adapters.outbound.session_ledger import SPENT, Counting
from starpulse.flow_metrics.model import cells, spend
from starpulse.flow_metrics.model.steps import session_increase
from starpulse.views.adapters.outbound import skill_cost

__all__ = ["PEER_STATE", "SignalFolds", "SpendNorm", "counting"]

_EVENT = machine_events.c
#: The event's task, under SQLite's unary `+` so the pass seeks by `seq`: through the task index it reads every event.
_UNINDEXED_TASK = literal_column(f"+{machine_events.name}.task_id")
#: Each task an event recorded after `seq`, at or after `since`, names: its key, when the newest of those took it into a
#: board state (null for none), and the newest one's `seq`.
_APPENDED = (
    select(
        task_uuid.key_of(_EVENT.task_id),
        func.max(case((and_(_EVENT.machine == BOARD_MACHINE, _EVENT.state.is_not(None)), _EVENT.occurred_at))),
        func.max(_EVENT.seq),
    )
    .where(_EVENT.seq > bindparam("seq"), _UNINDEXED_TASK.is_not(None), _EVENT.occurred_at >= bindparam("since"))
    .group_by(_UNINDEXED_TASK)
)
#: Moves when a machine event is recorded: what the follower's pass reads; a fold's spend wakes it through the bucket.
_CHANGED = f"SELECT max(seq) FROM {machine_events.name}"

#: The map each recent task's weights are kept under, by task:
#: `[when it last entered a board state, {phase: [profile, wte]}]`.
PEER_STATE = "signal_folds.spend_peer"


def counting(titled: Callable[[set[str]], Mapping[str, Mapping[str, Any]]]) -> Counting:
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

    return count


def _kept(state: Bucket, since: float = 0.0) -> dict[str, list]:
    """Each task's weights under `PEER_STATE` that entered a board state at or after `since`, by task."""
    return {task: value for task, value in kept.load_map(state, PEER_STATE).items() if value[0] >= since}


class SpendNorm:
    """Keeps the phase weights of each task that entered a board state lately."""

    def __init__(self, events: EventLog, state: Bucket, phase_machine: str | None) -> None:
        self._events = events
        self._state = state
        self._phase_machine = phase_machine
        self._passing = threading.Lock()  # a machine event's pass and a spend's run on their own threads
        self._spent: dict[str, float] = {}
        self._seq = 0  # the newest machine event taken in
        self._held: dict[str, list] | None = None  # what the state holds, read by the first pass

    def follow(self, stop: StopEvent, since: Callable[[], float]) -> None:
        """Keep the tasks that entered a board state at or after `since()`, then take in each new machine event as it is
        committed and each spend as it is kept, until `stop`."""
        kept.follow(self._state, f"{SPENT}.>", lambda: self.refresh(since()), stop)
        self._events.run_on_wake(stop, lambda: self.refresh(since()), "StarPulse: the spend norm pass failed", _CHANGED)

    def refresh(self, since: float) -> None:
        """Recompute the tasks an event recorded or spend published since the last pass names, and drop those that entered
        no board state at or after `since`."""
        with self._passing:
            self._refresh(since)

    def _refresh(self, since: float) -> None:
        if self._held is None:
            self._held = _kept(self._state)
        held = self._held
        with self._events.engine.connect() as db:
            appended = db.execute(_APPENDED, {"seq": self._seq, "since": since}).all()
        spent = kept.load_map(self._state, SPENT)
        stale = {task: held[task][0] for task, at in spent.items() if task in held and self._spent.get(task) != at}
        for task, entered, _ in appended:
            if times := [at for at in (entered, held.get(task, [None])[0]) if at is not None]:
                stale[task] = max(times)
        found = stays.of_tasks(self._events.engine, list(stale), live=True) if stale else {}
        for task, taken in found.items():
            rows = spend.phases(taken, self._phase_machine)
            entered = stale[task]
            value = [entered, {phase: [row["profile"], row["wte"]] for phase, row in rows.items()}]
            if entered >= since and held.get(task) != value:
                kept.keep_entry(self._state, PEER_STATE, task, value)
                held[task] = value
        for task in [task for task, (entered, _) in held.items() if entered < since]:
            kept.keep_entry(self._state, PEER_STATE, task, None)
            del held[task]
        self._seq = max([self._seq, *(seq for _, _, seq in appended)])
        self._spent = spent


class SignalFolds:
    """Reads a task's spend from its Stays."""

    def __init__(
        self,
        events: EventLog,
        state: Bucket,
        titled: Callable[[set[str]], Mapping[str, Mapping[str, Any]]] | None = None,
        in_cell: Callable[[tuple[str, int], Collection[str]], Mapping[str, Mapping[str, Any]]] | None = None,
        phase_machine: str | None = None,
        counted_once_since: float | None = None,
    ) -> None:
        self._counted_once_since = counted_once_since  # `[analytics] counted_once_since`
        self._phase_machine = (
            phase_machine  # the machine whose states are a task's phases (`spend.phases`); none: no phase rows
        )
        self._titled = titled  # the board's tasks, by id
        self._engine = events.engine
        self._state = state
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
        its spend over all its Stays, as `SpendNorm` last kept it. The board's `in_cell` says which of the recent tasks are in the cell, each call; no archived task of the cell is
        looked at. Without a board (`titled`, `in_cell`), no task has a cell and no peers."""
        titled = self._titled or (lambda _: {})
        mine = titled({task})
        own = spend.phases(stays.of_tasks(self._engine, [task], live=True)[task], self._phase_machine)
        cutoff = self._counted_once_since
        early = cutoff is not None and stays.overcounted(self._engine, task, cutoff)
        rows = {(task, phase): row | {"overcounted": early} for phase, row in own.items()}
        weighed: dict[tuple[str, str], tuple[str, float]] = {}
        peers: dict[str, Mapping[str, Any]] = {}
        if cells_of := {cell for cell in cells.norm_cells(mine, task) if cell is not None}:
            recent = _kept(self._state, since)
            for cell in cells_of:
                peers |= self._in_cell(cell, list(recent))
            for peer in peers:
                phases = recent[peer][1]
                weighed |= {(peer, phase): (profile, wte) for phase, (profile, wte) in phases.items()}
        return rows, weighed, {**peers, **mine}
