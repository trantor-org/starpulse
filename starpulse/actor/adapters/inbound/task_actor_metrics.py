"""The task actor's Prometheus exposition and the counts it serves."""

import math
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any

from starpulse.actor.adapters.inbound.actor_metrics import OTHER_REFUSAL
from starpulse.actor.adapters.inbound.task_actor_shared import _run_left
from starpulse.actor.model import derivation
from starpulse.board.adapters.holder_idle import HARNESS_MACHINE
from starpulse.board.model.feed.views import LEAN_READS
from starpulse.board.model.writes import Written

if TYPE_CHECKING:  # annotation only
    from starpulse.actor.adapters.inbound.task_actor import TaskActor

#: Seconds the exposition waits for the actor lock before it leaves out the series that need it.
_LOCK_WAIT_S = 2.0


class MetricsMixin:
    def _init_metrics(self) -> None:
        #: The last scrape's merged Review and idle holder counts, what they were read at, and until when they hold.
        self._counted: tuple[tuple[int, int, int], float, int, tuple[int, float, int]] | None = None

    def exposition(self: TaskActor) -> str:
        """Prometheus text of the actor's series (`ActorMetrics`) and its policy actions, the gauges read now."""
        self.publish()
        return self.metrics.exposition() + (self._policy.exposition() if self._policy is not None else "")

    def publish(self: TaskActor) -> None:
        """Set the gauges from the actor's state: whether start recovery finished, the tasks held for a pin, the merged
        Review tasks, the idle holders and the Ready tasks (kept as they were while another thread holds the lock past
        `_LOCK_WAIT_S`), and the oldest queued hook call."""
        metrics = self.metrics
        metrics.recovery_finished.set(int(self.ready.is_set()))
        if (held := self._held_counts()) is not None:
            pin_held, waiting, (idle, idle_since, ready) = held
            metrics.pin_held.set(pin_held)
            metrics.merged_waiting.set(waiting)
            metrics.idle_holders.set(idle)
            metrics.idle_since.set(int(idle_since))
            metrics.ready.set(ready)
        with self._noticing:
            metrics.hook_since.set(round(min((lane[0][0] for lane in self._lanes.values()), default=0)))

    def _held_counts(self: TaskActor) -> tuple[int, int, tuple[int, float, int]] | None:
        """The series that read the actor's state under its lock (the tasks held for a pin) and the merged Review tasks,
        read after it is released. None when another thread holds the lock past `_LOCK_WAIT_S`: a scrape must answer
        then, since a held lock is what the start gauge reports."""
        if not self._lock.acquire(timeout=_LOCK_WAIT_S):
            return None
        try:
            pin_held = len(self._pin_held)
        finally:
            self._lock.release()
        return pin_held, *self._counts()  # the feed reads hold no lock

    def _counts(self: TaskActor) -> tuple[int, tuple[int, float, int]]:
        """The merged Review and idle holder counts, read again only after a task or machine row delta, a pull request
        save or read, or the end of a delivery run a count waited on."""
        revision = (
            self._feed.row_revision,
            self._store.rev,
            self._pull_revision,
        )  # before the reads: a delta during them reads again
        if self._counted is None or self._counted[0] != revision or self._wall() >= self._counted[1]:
            tasks = self._feed.open_tasks(LEAN_READS)  # the counts read no verdict a task's description or edges draw
            waiting = sum(map(self._merged_review, tasks))
            idle, until = self._idle_holders(tasks)
            self._counted = (revision, until, waiting, idle)
        return self._counted[2], self._counted[3]

    def _idle_holders(self: TaskActor, tasks: Sequence[dict[str, Any]]) -> tuple[tuple[int, float, int], float]:
        """The In Progress tasks whose session reads settled with no event awaited (a settle the actor left to a resume
        that did not wake it, an attended task's excepted: its operator drives that session), when the oldest became so
        (0 when none; a time, not an age, since the text is rewritten only after a turn), and the Ready tasks waiting.
        With them, when the first delivery run one waits on can no longer be running, which no event says."""
        since, ready, until = [], 0, math.inf
        for agent in tasks:
            if agent["state"] == self._feed.roles.ready:
                ready += 1
            elif agent["state"] == self._feed.roles.working and agent.get("mode") != "attended":
                placed = self._feed.machine_task(HARNESS_MACHINE, agent["id"])
                if placed and placed["state"] != "active":
                    if not (awaited := self._awaits(agent)):
                        since.append(placed["active"])
                    elif (
                        awaited["event"] == "deliver machine"
                        and (opening := self._feed.delivery_phase)
                        and (delivery := self._feed.machine_task(opening, agent["id"]))
                    ):
                        now = self._wall()
                        if left := _run_left(delivery, now):
                            until = min(until, now + left)
        return (len(since), min(since, default=0.0), ready), until

    def _merged_review(self: TaskActor, agent: dict[str, Any]) -> bool:
        """Whether a Review task has a merged proof pull request, whatever move was tried or refused."""
        if agent["state"] != self._review or agent.get("frozen"):
            return False  # a frozen task keeps its lane: its merge is no wait the actor owes a move
        records = [self._record(url) for url in derivation.proof_prs(self._port, agent)]
        return any(record and record["state"] == "MERGED" for record in records)

    def timed_projection(self: TaskActor, project: Callable[[], None]) -> Callable[[], None]:
        """`project` that records how long each run took, however it ends."""

        def timed() -> None:
            started = self._clock()
            try:
                project()
            finally:
                self.metrics.projection.observe(self._clock() - started)

        return timed

    def _timed_derive(self: TaskActor, lane: str, hooked: bool, seconds: float) -> None:
        self.metrics.derive.labels(lane, str(hooked).lower()).observe(seconds)

    def _refused_by(self: TaskActor, written: Written) -> None:
        self.metrics.refusals.labels(written.rule or OTHER_REFUSAL).inc()

    def _landed(self: TaskActor, seconds: float) -> None:
        self.metrics.latency.observe(seconds)
