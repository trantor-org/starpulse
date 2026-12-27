"""The skill-cost series counted as each session ledger advances, and a task's spend read from its Stays' running totals.

A task's spend is weighed against the medians of its cell, which `SpendNorm`, run by the `signal-folds` context, stores
as tasks finish (`spend_norms`): a read looks them up, so it computes no other task's Stays and holds none.

`counting` is what a `SessionLedger` calls once a fold is written: it adds what the session's `cost` and `calls` results
gained to the skill series (`skill_cost`), which this process serves on its `/metrics`.
The ledger holds what it counted, so an export folds into the series once whatever the order it is delivered in.
"""

import json
import logging
import threading
import time
from collections.abc import Callable, Collection, Mapping
from dataclasses import replace
from typing import Any

from starpulse.event_log import kept, session_tasks
from starpulse.event_log.bucket import Bucket, Changes
from starpulse.event_log.event_log import EventLog
from starpulse.event_log.readmodel.read_model import ReadModel
from starpulse.event_log.tables import machine_events
from starpulse.event_log.wake import StopEvent
from starpulse.event_log.writer import client as writer_client
from starpulse.event_log.writer.writes import KeepSpendNorm, SpendMedian, SpendWeight
from starpulse.history.adapters.outbound import stays
from starpulse.history.adapters.outbound.session_ledger import SPENT, Counting
from starpulse.history.model import cells, spend
from starpulse.history.model.spend import Weight
from starpulse.history.model.steps import session_increase
from starpulse.views.adapters.outbound import skill_cost, slice_outliers, spend_norms
from starpulse.views.ports.signal_folds import Spend

__all__ = ["SignalFolds", "SpendNorm", "counting"]

logger = logging.getLogger(__name__)

#: Moves when a machine event is recorded: what the follower's pass reads; a fold's spend wakes it through the bucket.
_CHANGED = f"SELECT max(seq) FROM {machine_events.name}"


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
    """Stores each finished task's weights per phase and the medians of its cell, as it finishes or spends more."""

    def __init__(self, events: EventLog, state: Bucket, phase_machine: str | None) -> None:
        self._events = events
        self._state = state
        self._phase_machine = phase_machine
        self._passing = threading.Lock()  # a machine event's pass and a spend's run on their own threads
        self._spent: dict[str, float] = {}
        self._seq: int | None = None  # the newest machine event taken in; None before the first pass

    def follow(self, stop: StopEvent) -> None:
        """Take in the tasks that finished lately, then each new machine event as it is committed and each spend as it is
        kept, until `stop`."""
        # the first pass is long on a large store: taken here, before the watch, a stop waits for no thread of the
        # bucket's executor queued behind it, which the interpreter joins at exit
        try:
            self.refresh()
        except Exception:
            logger.exception("StarPulse: the spend norm pass failed")
        kept.follow(self._state, f"{SPENT}.>", self.refresh, stop)
        self._events.run_on_wake(stop, self.refresh, "StarPulse: the spend norm pass failed", _CHANGED)

    def refresh(self) -> None:
        """Store what the tasks an event recorded or spend published since the last pass names changed. The first pass
        takes the tasks a start weighs (`spend_norms.to_start_from`)."""
        with self._passing:
            engine = self._events.engine
            spent = kept.load_map(self._state, SPENT)
            newest = spend_norms.newest_event(engine)
            if self._seq is None:
                named = spend_norms.to_start_from(engine, time.time())
            else:
                named = spend_norms.appended(engine, self._seq)
                named |= {task for task, at in spent.items() if self._spent.get(task) != at}
            if named:
                self._keep(named)
            self._seq, self._spent = newest, spent

    def _keep(self, named: set[str]) -> None:
        """Weigh each of `named` that is finished and in a cell, and where its rows differ from those stored, store them
        with the medians of each cell it left or joined, in one write."""
        engine = self._events.engine
        found = ReadModel(engine).spend_tasks(named)
        if not found:
            return
        finished = {
            key: (task.uuid, task.finished_on.timestamp(), cell)
            for key, task in found.items()
            if task.finished_on and (cell := cells.cell_of({key: task._asdict()}, key))
        }
        taken = stays.of_tasks(engine, list(finished), live=True) if finished else {}
        rows: list[dict[str, Any]] = [
            {"task_id": uuid, "phase": phase, "kind": kind, "size": size, "profile": row["profile"]}
            | {"finished_on": finished_on, "wte": row["wte"], "steps": row["steps"]}
            for key, (uuid, finished_on, (kind, size)) in finished.items()
            for phase, row in spend.phases(taken[key], self._phase_machine).items()
        ]
        held = spend_norms.weights_of(engine, [task.uuid for task in found.values()])
        differing = {frozenset(row.items()) for row in held} ^ {frozenset(row.items()) for row in rows}
        changed = {dict(row)["task_id"] for row in differing}
        if not changed:
            return
        touched = {(row["kind"], row["size"]) for row in (*held, *rows) if row["task_id"] in changed}
        rows = [row for row in rows if row["task_id"] in changed]
        others = [row for row in spend_norms.weights_of(engine, cells=touched) if row["task_id"] not in changed]
        write = KeepSpendNorm(
            tasks=sorted(changed),
            cells=sorted(touched),
            weights=[SpendWeight(**row) for row in rows],
            norms=_medians(touched, [*others, *rows]),
        )
        writer_client.write(engine, write)


def _medians(touched: Collection[tuple[str, int]], rows: list[dict[str, Any]]) -> list[SpendMedian]:
    """The norm rows of each of `touched`, over its `rows` of the tasks finished in the window before its newest."""
    found = []
    for kind, size in touched:
        cell = [row for row in rows if (row["kind"], row["size"]) == (kind, size)]
        newest = max((row["finished_on"] for row in cell), default=0.0)
        peers = {
            (row["task_id"], row["phase"]): (row["profile"], row["wte"])
            for row in cell
            if row["finished_on"] >= newest - spend.PEER_HOURS * 3600
        }
        found += [
            SpendMedian(kind=kind, size=size, phase=phase, profile=profile or "", finished_on=newest, median=value)
            for (phase, profile), value in spend.norms(peers).items()
        ]
    return found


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
        self._settled: Mapping[str, Mapping[str, Any]] = {}  # the `slice_outliers.OUTLIERS` map, by task

    def follow(self, stop: StopEvent) -> None:
        """Hold the figures of each settled task (`slice_outliers`), as they are now and at each change, until `stop`: a
        read does not fetch them, so a reader that does not follow has none."""
        keys = f"{slice_outliers.OUTLIERS}.>"
        try:  # held before the first request, which the watch's replay may not be
            self._take_settled(self._state.entries(keys))
        except Exception:
            logger.warning("StarPulse: %s was not read", slice_outliers.OUTLIERS, exc_info=True)
        self._state.watch(self._take_settled, stop, keys)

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
        self._settled = settled  # swapped whole, so a read on another thread sees one map

    def task_spend(self, task: str, since: float, before: float | None = None) -> Spend:
        """`tasks_spend` of `task` alone."""
        return self.tasks_spend([task], since, before)[task]

    def weigh(self, task: str, since: float, before: float | None = None) -> Weight | None:
        """`weigh_many` of `task` alone."""
        return self.weigh_many([task], since, before)[task]

    def weigh_many(self, tasks: Collection[str], since: float, before: float | None = None) -> dict[str, Weight | None]:
        """`spend.weight` of each of `tasks`' spend (`tasks_spend`, over the Stays it entered before `before` when given)
        against its cell's norm, with the profile of its board Stays: the stored rows of the tasks in the norms are one
        read for all. None for a task with no spend."""
        held = stays.of_tasks(self._engine, tasks, live=True)
        read = self._spend_of(held, since, before)
        asked = {cell for _, norms, _ in read.values() for cell in norms}
        peers = spend_norms.peers_of(self._engine, asked, since)
        weights: dict[str, Weight | None] = {}
        for task, (rows, norms, labels) in read.items():
            weight = spend.weight(task, rows, labels, norms, peers.get(cells.cell_of(labels, task), {}))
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
        """Each of `tasks`' phase rows (`spend.phases`, read from its Stays' running totals), the stored medians of its
        (kind, size) cell where its newest task finished at or after `since`, and the board's labels of it. Without a
        board (`titled`), no task has a cell and no norm. However many `tasks`, the Stays, the overcounted marks and the
        norms are one read each. With `before`, a task's own rows count only the Stays it entered before then. `named` is
        the kind, size and labels of `tasks`, from a caller that has read their rows, so `titled` is not asked again."""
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
        cell_of = {task: cell for task in tasks if (cell := cells.cell_of(titled, task))}
        norms = spend_norms.norms_of(self._engine, set(cell_of.values()), since)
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
            cell = cell_of.get(task)
            found[task] = rows, {cell: norms[cell]} if cell in norms else {}, mine
        return found
