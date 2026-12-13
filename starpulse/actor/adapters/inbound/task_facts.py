"""The task actor's `TaskFacts` port: the pure derivation reads the board, the pull request store, the holder probe and
the actor's memory, and commands its effects, through the actor this adapter wraps."""

import logging
from collections.abc import Collection, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from starpulse.actor.model.derivation import Roles, epoch
from starpulse.board.model.seam import HELD, LaneRequest
from starpulse.pulls.adapters.outbound.pull_requests import landed, pull_record
from starpulse.pulls.adapters.outbound.unfinished import work_left

if TYPE_CHECKING:
    from starpulse.actor.adapters.inbound.task_actor import TaskActor

logger = logging.getLogger("starpulse.actor.adapters.inbound.task_actor")

#: Seconds a judged event subject keeps its answer: a dead wait leaves Waiting at once, so a fix is seen within it.


class ActorFacts:
    """`TaskFacts` over one `TaskActor`'s feed, store, probes and bookkeeping."""

    def __init__(self, actor: TaskActor, known: Mapping[str, dict[str, Any]] | None = None) -> None:
        self._actor = actor
        self._known = known or {}

    @property
    def roles(self) -> Roles:
        return self._actor._feed.roles

    @property
    def board_repo(self) -> str:
        return self._actor._board_repo

    def now(self) -> float:
        return self._actor._wall()

    def record(self, url: str) -> dict[str, Any] | None:
        return self._actor._record(url)

    def head_pushed_at(self, url: str) -> float:
        record = pull_record(self._actor._store, url, detailed=True)
        detail = (record or {}).get("detail") or {}
        opened = (detail.get("ci") or {}).get("createdAt")  # a pull request opened since carries no `headAt`
        return max(detail.get("headAt") or 0.0, epoch(opened or "") or 0.0)

    def citers(self, repo: str, number: int) -> Collection[str]:
        return self._actor._feed.citers((f"change:github:{repo}:{number}",))

    def delivered(self, name: str) -> Sequence[str]:
        return (self._actor._feed.held(name, lean=True) or {}).get("delivered", ())

    def own_prs(self, agent: dict[str, Any]) -> list[str]:
        return self._actor._own_prs(agent)

    def landed(self, record: dict[str, Any]) -> bool:
        return landed(self._actor._store, record)

    def memory(self, name: str) -> Any:
        return self._actor._memory.of(name)

    def comments(self, agent: dict[str, Any]) -> list[str] | None:
        return self._actor._comments(agent)

    def request(self, agent: dict[str, Any]) -> LaneRequest | None:
        return self._actor._request(agent)

    def dependency_needs(self, name: str) -> Sequence[str]:
        try:
            return (self._actor._read(name) or {}).get("dependencyNeeds") or ()
        except Exception as error:
            logger.warning("task actor: cannot read the dependency needs of %s: %s", name, error)
            return ()

    def unfinished(self, name: str) -> tuple[str, ...]:
        try:
            answered = self._merged_unfinished(name)
            return tuple(self._actor._unfinished(name)) if answered is None else answered
        except Exception as error:
            logger.warning("task actor: cannot read the unfinished work of %s: %s", name, error)
            self.unsettled()  # the read can succeed with no fact of the task changing: the next start derives it again
            return (f"the board's unfinished work cannot be read: {error}",)

    def _merged_unfinished(self, name: str) -> tuple[str, ...] | None:
        """The repositories the task modified with no merged pull request when it delivers a pull request, else None."""
        actor = self._actor
        if actor._submodules is None or not actor._board_repo or not (row := actor._read(name)):
            return None
        if not (cited := actor._feed.delivered(name)):
            return None
        records = [pull_record(actor._store, url) for url in cited]
        parent = actor._board_repo.rsplit("/", 1)[-1]
        return tuple(work_left(row.get("modifiedFiles") or (), records, actor._submodules(), parent))

    def started(self, name: str) -> bool:
        return self._actor._started(name)

    def alive(self, name: str) -> bool | None:
        try:
            return self._actor._alive(name)
        except Exception as error:
            self._actor._unsettled = True
            logger.warning("task actor: the holder of %s was not probed: %s", name, error)
            return None

    def owns_failure(self, name: str) -> bool:
        return self._actor._owns_failure(name)

    def settling(self, name: str) -> bool:
        return self._actor._settling == name

    def main_green(self) -> str | None:
        return self._actor.reads.main_green()

    def is_open(self, name: str) -> bool:
        return self._actor._feed.is_open(name)

    def is_done(self, name: str) -> bool:
        return self._actor._feed.is_done(name)

    def is_archived(self, name: str) -> bool:
        return self._actor._feed.is_archived(name)

    def task(self, name: str) -> dict[str, Any] | None:
        return self._known.get(name) or self._actor._feed.task(name, lean=True)

    def open_dependencies(self) -> list[dict[str, Any]]:
        return self._actor._feed.open_tasks({"dependencies"})

    @property
    def delivery_phase(self) -> str | None:
        return self._actor._feed.delivery_phase

    def machine_task(self, phase: str, name: str) -> dict[str, Any] | None:
        return self._actor._feed.machine_task(phase, name)

    def delivery_begun(self, name: str) -> bool:
        feed = self._actor._feed
        phase = feed.delivery_phase
        if not phase or not (placed := feed.machine_task(phase, name)):
            return False
        # entering the phase places the row at its initial state; a delivery step can return it there, as a re-run of the docs
        # check does, so the trail says whether it ever left
        initial = {state["id"] for state in feed.machines[phase]["states"] if state["initial"]}
        return any(step["state"] not in initial for step in (placed, *(placed.get("trail") or ())))

    def holder_gone(self, name: str) -> bool:
        holder = str((self._actor._read(name) or {}).get("assignee") or "")
        return not holder or self._actor._session_gone(holder)

    def phases(self) -> list[str]:
        return sorted({phase for sequence in self._actor._sequences.values() for phase in sequence})

    def sequence(self, agent: dict[str, Any]) -> Sequence[str]:
        return self._actor._sequence(agent)

    def waiting_on(self, agent: dict[str, Any]) -> str | None:
        return self._actor._gate.waiting_on(agent)

    def heard(self, name: str) -> Sequence[str]:
        return self._actor._heard.get(name, ())

    def unsettled(self) -> None:
        self._actor._unsettled = True

    def note_hold(self, agent: dict[str, Any], reasons: tuple[str, ...], prefix: str = HELD) -> None:
        self._actor._note_hold(agent, reasons, prefix)

    def pin_held(self, name: str, on: bool) -> None:
        (self._actor._pin_held.add if on else self._actor._pin_held.discard)(name)
