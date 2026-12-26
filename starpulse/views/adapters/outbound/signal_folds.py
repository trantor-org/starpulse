"""The skill-cost series counted as each session ledger advances, and a task's spend read from its Stays' running totals.

The phases of a task's peers, which its norm is drawn over, are kept in the `state` bucket (`kept`) by `SpendNorm`, which
the `signal-folds` context runs: it recomputes only a task a new machine event or new spend names, so a read computes no
other task's Stays. A reader (`SignalFolds.follow`) holds them in memory as the bucket hands them on, so a read fetches
none.

`counting` is what a `SessionLedger` calls once a fold is written: it adds what the session's `cost` and `calls` results
gained to the skill series (`skill_cost`), which this process serves on its `/metrics`.
The ledger holds what it counted, so an export folds into the series once whatever the order it is delivered in.
"""

import json
import logging
import threading
from collections import defaultdict
from collections.abc import Callable, Collection, Mapping
from dataclasses import replace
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
from starpulse.views.adapters.outbound import skill_cost, slice_outliers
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
        self._settled: Mapping[str, Mapping[str, Any]] = {}  # the `slice_outliers.OUTLIERS` map, by task

    def follow(self, stop: StopEvent) -> None:
        """Hold the peers' weights `SpendNorm` keeps and the figures of each settled task (`slice_outliers`), as they are
        now and at each change, until `stop`: a read fetches neither, so a reader that does not follow has none."""
        for name, take in ((PEER_STATE, self._take), (slice_outliers.OUTLIERS, self._take_settled)):
            keys = f"{name}.>"
            try:  # held before the first request, which the watch's replay may not be
                take(self._state.entries(keys))
            except Exception:
                logger.warning("StarPulse: %s was not read", name, exc_info=True)
            self._state.watch(take, stop, keys)

    def settled(self) -> Mapping[str, Mapping[str, Any]]:
        """Each settled task's figures as it settled (`slice_outliers.record`), by task."""
        return self._settled

    def _take_settled(self, changes: Changes) -> None:
        settled = dict(self._settled)
        for key, value in changes.items():
            task = kept.entry_of(slice_outliers.OUTLIERS, key)
            if value is None:
                settled.pop(task, None)
            else:
                settled[task] = json.loads(value)
        self._settled = settled  # swapped whole, as the peers are

    def _take(self, changes: Changes) -> None:
        peers = dict(self._peers.held)
        for key, value in changes.items():
            task = kept.entry_of(PEER_STATE, key)
            if value is None:
                peers.pop(task, None)
            else:
                entered, phases = json.loads(value)
                peers[task] = entered, [((task, phase), (profile, wte)) for phase, (profile, wte) in phases.items()]
        named = {kept.entry_of(PEER_STATE, key) for key, value in changes.items() if value is not None}
        board = (self._titled or (lambda _: {}))(named) if named else {}
        new_cell = {task: cells.cell_of(board, task) for task in named}
        moves: dict[Cell, tuple[list[str], list[str]]] = defaultdict(lambda: ([], []))  # who leaves and joins each cell
        touched = [kept.entry_of(PEER_STATE, key) for key in changes]
        for task in touched:
            if was := self._cell_of.get(task):
                moves[was][0].append(task)
            if cell := new_cell.get(task):
                moves[cell][1].append(task)
        found = dict(self._peers.cells)
        for cell, (leaving, joining) in moves.items():
            _, held, weighed = found.pop(cell, (0.0, {}, spend.CellPeers(cell, {})))
            members = dict(held)
            for task in leaving:
                del members[task]
            members.update((task, {"kind": cell[0], "size": cell[1]}) for task in joining)
            if members:
                rows = dict(chain.from_iterable(peers[task][1] for task in joining))
                found[cell] = min(peers[task][0] for task in members), members, weighed.changed(leaving, rows)
        for task in touched:
            self._cell_of.pop(task, None)
        self._cell_of |= new_cell
        # swapped whole and never changed after, so a read on another thread sees one map
        self._peers = _Peers(peers, found)

    def task_spend(self, task: str, since: float, before: float | None = None) -> Spend:
        """`tasks_spend` of `task` alone."""
        return self.tasks_spend([task], since, before)[task]

    def weigh(self, task: str, since: float, before: float | None = None) -> Weight | None:
        """`weigh_many` of `task` alone."""
        return self.weigh_many([task], since, before)[task]

    def weigh_many(self, tasks: Collection[str], since: float, before: float | None = None) -> dict[str, Weight | None]:
        """`spend.weight` of each of `tasks`' spend (`tasks_spend`, over the Stays it entered before `before` when given)
        against its cell's peers, with the profile of its board Stays: the peers' steps come from their Stays, one read
        for all, so a call costs the recent tasks of the cells asked for. None for a task with no spend."""
        held = stays.of_tasks(self._engine, tasks, live=True)
        read = self._spend_of(held, since, before)
        peers = {peer for rows, _, labels in read.values() if rows for peer in labels}
        totals = {}
        for peer, taken in (stays.of_tasks(self._engine, peers, live=True) if peers else {}).items():
            found = spend.phases(taken, self._phase_machine).values()
            totals[peer] = (sum(row["steps"] for row in found), sum(row["wte"] for row in found))
        weights: dict[str, Weight | None] = {}
        for task, (rows, weighed, labels) in read.items():
            mine = {peer: totals[peer] for peer in labels if peer in totals}
            weight = spend.weight(task, rows, labels, weighed, mine)
            weights[task] = weight and replace(
                weight,
                profile=spend.spent_profile(
                    pair
                    for stay in held[task]
                    if stay["machine"] == "board" and (before is None or stay["enteredAt"] < before)
                    for pair in stay["spend"] or ()
                ),
            )
        return weights

    def tasks_spend(
        self,
        tasks: Collection[str],
        since: float,
        before: float | None = None,
        *,
        named: Mapping[str, Mapping[str, Any]] | None = None,
    ) -> dict[str, Spend]:
        """Each of `tasks`' phase rows (`spend.phases`, read from its Stays' running totals), the phase rows of the tasks
        in its (kind, size) cell that entered a board state at or after `since`,
        as `spend.task_spend` weighs it against them, and the board's labels of those tasks and it. A peer's row is its
        spend over all its Stays, as `SpendNorm` last kept it. The follower placed each peer in its cell (the board's
        `titled`) as it took the peer in, so a read looks its cell up. Without a board (`titled`), no task has a cell and no
        peers. However many `tasks`, the Stays and the overcounted marks are one read each. With `before`, a task's own rows
        count only the Stays it entered before then. `named` is the kind, size and labels of `tasks`, from a caller that
        has read their rows, so `titled` is not asked again."""
        return self._spend_of(stays.of_tasks(self._engine, tasks, live=True), since, before, named)

    def _spend_of(
        self,
        held: Mapping[str, list[dict[str, Any]]],
        since: float,
        before: float | None,
        named: Mapping[str, Mapping[str, Any]] | None = None,
    ) -> dict[str, Spend]:
        tasks = list(held)
        titled = named if named is not None else (self._titled or (lambda _: {}))(set(tasks))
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
        return live, weighed.changed(members.keys() - live.keys(), {})
