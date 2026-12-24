"""The skill-cost series counted as each session ledger advances, and a task's spend read from its Stays' running totals.

The phases of a task's peers, which its norm is drawn over, are kept in the `state` bucket (`kept`) by `SpendNorm`, which
the `signal-folds` context runs: it recomputes only a task a new machine event or new spend names, so a read computes no
other task's Stays. A reader (`SignalFolds.follow`) holds them in memory as the bucket hands them on, so a read fetches
none.

`counting` is what a `SessionLedger` calls once a fold is written: it adds what the session's `cost` and `calls` results
gained to the skill series (`skill_cost`), which reach the Page API's `/metrics` from this process in multiprocess mode.
The ledger holds what it counted, so an export folds into the series once whatever the order it is delivered in.
"""

import json
import logging
import threading
from collections import defaultdict
from collections.abc import Callable, Collection, Mapping
from functools import cache
from itertools import chain
from typing import Any, NamedTuple

from sqlalchemy import and_, bindparam, case, func, literal_column, select

from starpulse.contracts.bucket import Changes
from starpulse.event_log import kept, machine_refs, session_tasks
from starpulse.event_log.bucket import Bucket
from starpulse.event_log.event_log import EventLog
from starpulse.event_log.readmodel import task_uuid
from starpulse.event_log.tables import BOARD_MACHINE, epoch, machine_events
from starpulse.event_log.wake import StopEvent
from starpulse.history.adapters.outbound import stays
from starpulse.history.adapters.outbound.session_ledger import SPENT, Counting
from starpulse.history.model import cells, spend
from starpulse.history.model.spend import Weight
from starpulse.history.model.steps import session_increase
from starpulse.views.adapters.outbound import skill_cost
from starpulse.views.ports.signal_folds import Spend, Weighed

__all__ = ["PEER_STATE", "SignalFolds", "SpendNorm", "counting"]

logger = logging.getLogger(__name__)

_EVENT = machine_events.c
#: The event's task, under SQLite's unary `+` so the pass seeks by `seq`: through the task index it reads every event.
_UNINDEXED_TASK = literal_column(f"+{machine_events.name}.task_id")
#: Each task an event recorded after `seq`, at or after `since`, names: its key, when the newest of those took it into a
#: board state (null for none), and the newest one's `seq`.
_APPENDED = (
    select(
        task_uuid.key_of(_EVENT.task_id),
        epoch(
            func.max(
                case(
                    (
                        and_(_EVENT.machine_id == machine_refs.id_of(BOARD_MACHINE), _EVENT.state_id.is_not(None)),
                        _EVENT.occurred_on,
                    )
                )
            )
        ),
        func.max(_EVENT.seq),
    )
    .where(_EVENT.seq > bindparam("seq"), _UNINDEXED_TASK.is_not(None), _EVENT.occurred_on >= bindparam("since"))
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
        # the first pass is long on a large store: taken here, before the watch, a stop waits for no thread of the
        # bucket's executor queued behind it, which the interpreter joins at exit
        try:
            self.refresh(since())
        except Exception:
            logger.exception("StarPulse: the spend norm pass failed")
        kept.follow(self._state, f"{SPENT}.>", lambda: self.refresh(since()), stop)
        self._events.run_on_wake(stop, lambda: self.refresh(since()), "StarPulse: the spend norm pass failed", _CHANGED)

    def refresh(self, since: float) -> None:
        """Recompute the tasks an event recorded or spend published since the last pass names, and drop those that entered
        no board state at or after `since`."""
        with self._passing:
            self._refresh(since)

    def _refresh(self, since: float) -> None:
        if self._held is None:
            self._held = kept.load_map(self._state, PEER_STATE)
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


Cell = tuple[str, int]


class _Peers(NamedTuple):
    """The weights `SpendNorm` keeps, as the follower last took them: each peer's `[entered, rows]`, and each cell's
    oldest entry, member tasks and rows, so a read looks its cell up and groups no peer."""

    held: Mapping[str, tuple[float, list[tuple[tuple[str, str], tuple[str, float]]]]]
    cells: Mapping[Cell, tuple[float, Mapping[str, Mapping[str, Any]], spend.CellPeers]]


class SignalFolds:
    """Reads a task's spend from its Stays."""

    def __init__(
        self,
        events: EventLog,
        state: Bucket,
        titled: Callable[[set[str]], Mapping[str, Mapping[str, Any]]] | None = None,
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
        # the weights kept under `PEER_STATE` by task (when it entered a state, and each (task, phase) with its (profile, wte)), and by cell
        self._peers = _Peers({}, {})
        self._cell_of: dict[
            str, Cell | None
        ] = {}  # each peer's cell, from the board's tasks when the follower took it in

    def follow(self, stop: StopEvent) -> None:
        """Hold the peers' weights `SpendNorm` keeps, as they are now and at each change, until `stop`: a read fetches
        none of them, so a reader that does not follow has no peers."""
        keys = f"{PEER_STATE}.>"
        try:  # held before the first request, which the watch's replay may not be
            self._take(self._state.entries(keys))
        except Exception:
            logger.warning("StarPulse: the peers' weights were not read", exc_info=True)
        self._state.watch(self._take, stop, keys)

    def _take(self, changes: Changes) -> None:
        peers = dict(self._peers.held)
        was = self._cell_of
        for key, value in changes.items():
            task = kept.entry_of(PEER_STATE, key)
            if value is None:
                peers.pop(task, None)
            else:
                entered, phases = json.loads(value)
                peers[task] = entered, [((task, phase), (profile, wte)) for phase, (profile, wte) in phases.items()]
        named = {kept.entry_of(PEER_STATE, key) for key, value in changes.items() if value is not None}
        board = (self._titled or (lambda _: {}))(named) if named else {}
        of = {task: cell for task, cell in self._cell_of.items() if task in peers}
        of |= {task: cells.cell_of(board, task) for task in named}
        members: dict[Cell, list[str]] = defaultdict(list)
        for task, cell in of.items():
            if cell:
                members[cell].append(task)
        self._cell_of = of
        touched = [kept.entry_of(PEER_STATE, key) for key in changes]
        changed = {held.get(task) for task in touched for held in (was, of)}
        # swapped whole and never changed after, so a read on another thread sees one map
        self._peers = _Peers(
            peers,
            {
                cell: self._peers.cells[cell]
                if cell not in changed
                else (
                    min(peers[task][0] for task in tasks),
                    {task: {"kind": cell[0], "size": cell[1]} for task in tasks},
                    spend.CellPeers(cell, dict(chain.from_iterable(peers[task][1] for task in tasks))),
                )
                for cell, tasks in members.items()
            },
        )

    def task_spend(self, task: str, since: float, before: float | None = None) -> Spend:
        """`tasks_spend` of `task` alone."""
        return self.tasks_spend([task], since, before)[task]

    def weigh(self, task: str, since: float, before: float | None = None) -> Weight | None:
        """`spend.weight` of `task`'s spend (`task_spend`, over the Stays it entered before `before` when given) against its
        cell's peers: their steps come from their Stays, one read for all, so a call costs the cell's recent tasks. None
        for a task with no spend."""
        rows, weighed, labels = self.task_spend(task, since, before)
        held = stays.of_tasks(self._engine, [peer for peer in labels if peer != task], live=True) if rows else {}
        totals = {}
        for peer, taken in held.items():
            found = spend.phases(taken, self._phase_machine).values()
            totals[peer] = (sum(row["steps"] for row in found), sum(row["wte"] for row in found))
        return spend.weight(task, rows, labels, weighed, totals)

    def tasks_spend(self, tasks: Collection[str], since: float, before: float | None = None) -> dict[str, Spend]:
        """Each of `tasks`' phase rows (`spend.phases`, read from its Stays' running totals), the phase rows of the tasks
        in its (kind, size) cell that entered a board state at or after `since`,
        as `spend.task_spend` weighs it against them, and the board's labels of those tasks and it. A peer's row is its
        spend over all its Stays, as `SpendNorm` last kept it. The follower placed each peer in its cell (the board's
        `titled`) as it took the peer in, so a read looks its cell up. Without a board (`titled`), no task has a cell and no
        peers. However many `tasks`, the Stays and the overcounted marks are one read each. With `before`, a task's own rows
        count only the Stays it entered before then."""
        titled = (self._titled or (lambda _: {}))(set(tasks))
        held = stays.of_tasks(self._engine, tasks, live=True)
        cutoff = self._counted_once_since
        early = stays.overcounted(self._engine, tasks, cutoff) if cutoff is not None else set()
        sessions = session_tasks.counts(self._engine, tasks)
        peers_of = cache(lambda cell: self._peers_in(self._peers, cell, since))
        found: dict[str, Spend] = {}
        for task in tasks:
            mine = {task: titled[task]} if task in titled else {}
            kept = [stay for stay in held[task] if before is None or stay["enteredAt"] < before]
            own = spend.phases(kept, self._phase_machine)
            rows = {
                (task, phase): row
                | {"overcounted": task in early, "sessions": sessions[task] if phase == "setup" else None}
                for phase, row in own.items()
            }
            peers, weighed = peers_of(cells.cell_of(mine, task))
            found[task] = rows, weighed, {**peers, **mine}
        return found

    @staticmethod
    def _peers_in(known: _Peers, cell: Cell | None, since: float) -> tuple[Mapping[str, Mapping[str, Any]], Weighed]:
        """The peers of `cell` that entered a board state at or after `since`, and their rows: the cell's own entry unless
        the follower has not yet dropped one older."""
        if (found := known.cells.get(cell) if cell else None) is None:
            return {}, {}
        oldest, members, weighed = found
        if oldest >= since:
            return members, weighed
        live = {peer: found for peer, found in members.items() if known.held[peer][0] >= since}
        return live, weighed.without(members.keys() - live.keys())
