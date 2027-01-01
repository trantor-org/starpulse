"""The skill-cost series counted as each session ledger advances, and a task's spend read from its Stays' running totals.

A task's spend is weighed against the medians of its cell, which `SpendNorm`, run by the `signal-folds` context, stores
as tasks finish (`spend_norms`): a read looks them up, so it computes no other task's Stays and holds none.

`counting` is what a `SessionLedger` calls once a fold is written: it adds what the session's `cost` and `calls` results
gained to the skill series (`skill_cost`), which this process serves on its `/metrics`.
The ledger holds what it counted, so an export folds into the series once whatever the order it is delivered in.
"""

import logging
import threading
import time
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import replace
from datetime import datetime
from typing import Any

from pydantic_core import from_json, to_json

from starpulse.contracts.requests.filters import Term
from starpulse.event_log.log.event_log import EventLog
from starpulse.event_log.readers import moments
from starpulse.event_log.readmodel.read_model import ReadModel
from starpulse.event_log.schema.tables import machine_events
from starpulse.event_log.schema.tables import spend_records as spend_records_table
from starpulse.event_log.sessions import tasks as session_tasks
from starpulse.event_log.state import kept
from starpulse.event_log.state.bucket import Bucket
from starpulse.event_log.wakes.wake import StopEvent
from starpulse.event_log.writer import client as writer_client
from starpulse.event_log.writer.writes import KeepSpendNorm, SpendMedian, SpendWeight
from starpulse.history.model import cells, spend
from starpulse.history.model.ledger import SPENT, Counting
from starpulse.history.model.spend import Weight
from starpulse.history.model.steps import session_increase
from starpulse.history.ports.task_spend import SpentStays
from starpulse.views.adapters.outbound import skill_cost
from starpulse.views.adapters.outbound.spend import norms as spend_norms
from starpulse.views.adapters.outbound.spend import records as spend_records
from starpulse.views.adapters.outbound.spend import reply as spend_reply
from starpulse.views.ports.signal_folds import Spend

__all__ = ["SignalFolds", "SpendNorm", "counting"]

logger = logging.getLogger(__name__)

#: The most tasks already weighed whose records and phases one write fills in.
_BATCH = 1000

#: Moves when a machine event is recorded, which the follower's pass reads, and when an edit drops a task's record
#: (`spend_records`); a fold's spend wakes it through the bucket.
_CHANGED = (
    f"SELECT coalesce(max(seq), 0) * 1000000 + (SELECT count(*) FROM {spend_records_table.name}) "
    f"FROM {machine_events.name}"
)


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
    """Stores each finished task's weights per phase and the medians of its cell, as it finishes or spends more.
    `on_first_pass` is called once, when the first pass to succeed has stored them. With `folds`, it also raises
    `over_norm` for each running task whose new spend is past its norm's flag ratio."""

    def __init__(
        self,
        events: EventLog,
        stays: SpentStays,
        state: Bucket,
        phase_machine: str | None,
        on_first_pass: Callable[[], object] = lambda: None,
        folds: SignalFolds | None = None,
    ) -> None:
        self._on_first_pass = on_first_pass
        self._folds = folds
        self._said: set[str] = set()  # the UUIDs `over_norm` was raised for, so each is weighed no more
        self._events = events
        self._stays = stays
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
        takes the tasks a start weighs (`spend_norms.to_start_from`) and those spending lately, which may have spent while
        no pass ran."""
        with self._passing:
            engine = self._events.engine
            spent = kept.load_map(self._state, SPENT)
            newest = spend_norms.newest_event(engine)
            if self._seq is None:
                named = spend_norms.to_start_from(engine, time.time())
            else:
                named = spend_norms.appended(engine, self._seq)
            spending = {task for task, at in spent.items() if self._spent.get(task) != at}  # at first, every one
            named |= spending
            weighed, lacking = sorted(named), sorted(spend_norms.unrecorded(engine))
            # in batches: the first pass over a large store has more to write than the writer takes at once
            for first in range(0, max(len(weighed), len(lacking), 1), _BATCH):
                batch = slice(first, first + _BATCH)
                self._keep(set(weighed[batch]), lacking[batch])
            self._say_over_norm(spending)  # against the norms just stored
            first = self._seq is None
            self._seq, self._spent = newest, spent
            if first:
                self._on_first_pass()

    def _say_over_norm(self, spending: Collection[str]) -> None:
        if self._folds is None or not spending:
            return
        # a task runs while its holder's session does; one that does not is left unsaid, to be weighed when it next spends
        held = session_tasks.unended(self._events.engine, claimed=True)
        running = {key: row.uuid for key, row in held.items() if key in spending and row.uuid not in self._said}
        since = time.time() - spend.PEER_HOURS * 3600
        for key in self._folds.over_norm(running, since) if running else ():
            if moments.raise_over_norm(self._events, running[key]):
                self._said.add(running[key])

    def _keep(self, named: set[str], lacking: Sequence[str]) -> None:
        """Weigh each of `named` that is finished, and where its rows differ from those stored, store them with the
        medians of each cell it left or joined, and the records those move (`spend_records.recomputed`), in one write, with
        the records and phases `lacking` of tasks already weighed. A task first weighed after it left every norm's window
        (`spend_norms.read_since`) moves no median. A task with a turn (`spend.holds_turn`) stores no weights, so moves no
        norm or median; its record is read from its phases."""
        engine = self._events.engine
        found = ReadModel(engine).spend_tasks(named) if named else {}
        finished = {
            key: (task.uuid, task.finished_on.timestamp(), cells.cell_of({key: task._asdict()}, key) or spend.NO_CELL)
            for key, task in found.items()
            if task.finished_on
        }
        # a task already weighed is read again for its phases alone, so filling them in moves no weight or norm
        unfilled = ReadModel(engine).spend_tasks_of(set(lacking) - {uuid for uuid, _, _ in finished.values()})
        keys = {key: uuid for key, (uuid, _, _) in finished.items()} | {
            key: task.uuid for key, task in unfilled.items()
        }
        taken = self._stays.of_tasks(engine, list(keys), live=True) if keys else {}
        spent = {uuid: spend.phases(taken[key], self._phase_machine) for key, uuid in keys.items()}
        rows: list[dict[str, Any]] = [
            {"task_id": uuid, "phase": phase, "kind": kind, "size": size, "profile": row["profile"]}
            | {"finished_on": finished_on, "wte": row["wte"], "steps": row["steps"], "built": row["built"]}
            for key, (uuid, finished_on, (kind, size)) in finished.items()
            for phase, row in spent[uuid].items()
            if not spend.holds_turn(taken[key])
        ]
        held = spend_norms.weights_of(engine, [task.uuid for task in found.values()])
        differing = {frozenset(row.items()) for row in held} ^ {frozenset(row.items()) for row in rows}
        changed = {dict(row)["task_id"] for row in differing}
        read = spend_norms.read_since(time.time())
        unread = {uuid for uuid, finished_on, _ in finished.values() if finished_on < read}
        unread -= {row["task_id"] for row in held}
        touched = {(row["kind"], row["size"]) for row in (*held, *rows) if row["task_id"] in changed - unread}
        touched.discard(spend.NO_CELL)
        rows = [row for row in rows if row["task_id"] in changed]
        others = [row for row in spend_norms.weights_of(engine, cells=touched) if row["task_id"] not in changed]
        norms = _medians(touched, [*others, *rows])
        moved = spend_records.recomputed(engine, changed, rows, touched, norms, spent)
        if not (changed or moved.recorded or moved.phased or moved.stepped):
            return
        write = KeepSpendNorm(
            tasks=sorted(changed),
            cells=sorted(touched),
            weights=[SpendWeight(**row) for row in rows],
            norms=norms,
            **moved._asdict(),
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
        built = {row["task_id"]: row["built"] for row in cell}
        found += [
            SpendMedian(kind=kind, size=size, phase=phase, profile=profile or "", finished_on=newest, median=value)
            for (phase, profile), value in spend.norms(peers, built).items()
        ]
    return found


class SignalFolds:
    """Reads a task's spend from its Stays."""

    def __init__(
        self,
        events: EventLog,
        stays: SpentStays,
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
        self._stays = stays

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
        held = self._stays.of_tasks(self._engine, tasks, live=True)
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

    def over_norm(self, tasks: Collection[str], since: float) -> list[str]:
        """Which of `tasks` have spent over `spend.FLAG_RATIO` times their norm, leaving out spend that reads high."""
        found = []
        for task, (rows, norms, labels) in self.tasks_spend(tasks, since).items():
            weighed = spend.task_spend(rows, labels, norms)
            if weighed and weighed[0]["above_norm"] and not any(row["overcounted"] for row in weighed):
                found.append(task)
        return found

    def spend_reply(self, task: str, since: float, named: Mapping[str, Any]) -> str:
        """`task`'s spend as `GET /api/v1/tasks/{id}/spend` answers it: its record (`spend_records`) and its phase rows,
        assembled by one statement (`spend_reply`); `named` is its kind, size and labels."""
        cell = cells.cell_of({task: named}, task)
        cutoff = self._counted_once_since
        read = from_json(
            spend_reply.reply(
                self._engine, task, phase_machine=self._phase_machine, cutoff=cutoff, cell=cell, since=since
            )
        )
        row = [*read.pop("task"), *read.pop("totals"), *(read.pop("medians") or (None, None))]
        (record,) = spend_records.records([row])
        return to_json(record | read).decode()

    def spend_records(
        self,
        groups: Sequence[Sequence[Term]],
        after: tuple[datetime, str] | None,
        limit: int,
        now: float,
        *,
        phases: bool = False,
    ) -> tuple[list[dict[str, Any]], int]:
        """`spend_records.listed` over this log, against the norms read at `now`; with `phases`, each with its own."""
        since = now - spend.PEER_HOURS * 3600
        records, total = spend_records.listed(self._engine, groups, after, limit, since)
        if not phases:
            return records, total
        cutoff, keys = self._counted_once_since, [record["key"] for record in records]
        early = self._stays.overcounted(self._engine, keys, cutoff) if cutoff is not None else set()
        return spend_records.detailed(self._engine, records, since, early), total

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
        return self._spend_of(self._stays.of_tasks(self._engine, tasks, live=True), since, before, named)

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
        early = self._stays.overcounted(self._engine, tasks, cutoff) if cutoff is not None else set()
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
