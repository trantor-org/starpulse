"""Phase advances: a skill machine reaching an exit state moves its task's phase."""

from collections.abc import Callable, Iterable, Mapping, Sequence
from itertools import takewhile
from typing import TYPE_CHECKING, Any

from starpulse.actor.adapters.inbound.shared import BOARD, logger
from starpulse.actor.model import derivation
from starpulse.actor.model.effects import effects_of
from starpulse.board.model.board_feed import sequence_of
from starpulse.event_log.wakes.wake import StopEvent
from starpulse.machine_engine.model.phase import standing

if TYPE_CHECKING:  # annotation only
    from starpulse.actor.adapters.inbound.task_actor import TaskActor


class PhasesMixin:
    def _init_phases(
        self, advance: Callable[[str, str, str], bool | None] | None, sequences: Mapping[str, Sequence[str]]
    ) -> None:
        self._advance = advance
        #: The phases a task of each type goes through, in order (`[sequences]`); `default` serves an unnamed type.
        self._sequences = sequences

    def _exit_all(self: TaskActor, tasks: Sequence[Mapping[str, Any]], stop: StopEvent | None = None) -> None:
        """Send the exit event each of `tasks`, and each open task a phase machine places, is due, taking the lock once
        per task and stopping at the first task a stopped actor reaches. A phase machine keeps every placement it made (tens of thousands, nearly all of closed tasks), and
        `_exit_phase` reads every parent for the task it takes, so each open task is swept once and a closed task's
        placement not at all."""
        agents = {agent["id"]: agent for agent in self._feed.open_tasks({"entered_on"})}
        memories = self._memories() if self._memories else {}
        open_ids = agents.keys()
        names = {agent["id"] for agent in tasks} if BOARD in self._links else set()
        for parent in self._links.keys() - {BOARD}:
            names.update(
                name for name in self._feed.machine_task_ids(parent) if self._feed.current_id(name) in open_ids
            )
        swept = sorted(names)
        for name in swept:
            if stop is not None and stop.is_set():
                break  # a stopped actor closes its notices: an exit made after would miss its hook
            try:
                # a task owing none waited, live, behind the changes the lock served instead
                if self._exit_owed(name, memories.get(name), agents.get(name)):
                    self._yield()
                    with self._lock:
                        if stop is not None and stop.is_set():
                            break
                        self._exit_phase(name)
            except Exception:  # one task's failure leaves the others their exit
                logger.exception("task actor: cannot send the phase exit of %s at start", name)

    def _exit_phase(self: TaskActor, task: str) -> None:
        """Send the exit event of the phase `task` is in when that phase's skill machine sits in the state its link exits
        on. A skill machine the current phase does not link never counts, so a late final event of an earlier phase's
        skill advances nothing."""
        exited = self._memory.of(task).get("exited") or {}
        for parent, links in self._links.items():
            if due := self._exit_due(parent, links, task, exited):
                phase, event, sent = due
                target = self._moves.get((phase["state"], event)) if parent == BOARD else None
                if target and target == self._feed.roles.review and derivation.holder_at_work(self._port, task):
                    continue  # unsent: the `ready_pulls` field moves the task once its holder stops
                exited[parent] = sent
                if target:  # the Board's lane is the task's status: the exit is that write, not an event beside it
                    self._memory.keep(
                        task, exited=exited
                    )  # a transient refusal clears it (`_write`), so the next pass goes again
                    landed = self._write(
                        task,
                        target,
                        f"{phase['state']} phase exited on {event}",
                        self._clock(),
                        phase["state"],
                        effects=effects_of(self._feed.roles, phase["state"], "", target),
                        event=event,
                    )
                    exited = self._memory.of(task).get("exited") or {}  # a transient refusal cleared the marker
                    if not landed and BOARD in exited:  # the rules refused it, which the record must not remember
                        self._exit_refused[task] = exited.pop(BOARD)
                        self._memory.keep(task, exited=exited or None)
                else:
                    if (
                        self._advance(parent, task, event) is False
                    ):  # the log refused the send: no marker, the exit goes again
                        exited.pop(parent)
                    self._memory.keep(task, exited=exited or None)

    def _exit_owed(
        self: TaskActor, task: str, memory: Mapping[str, Any] | None = None, agent: dict[str, Any] | None = None
    ) -> bool:
        """Whether `task` owes a phase exit, read without the lock: the sweep takes the lock only for a task that does. A
        `memory` and `agent` the sweep read with the rest stand for the reads of its own; `_exit_phase` reads them again."""
        exited = (self._memory.of(task) if memory is None else memory).get("exited") or {}
        return any(self._exit_due(parent, links, task, exited, agent) for parent, links in self._links.items())

    def _exit_due(
        self: TaskActor,
        parent: str,
        links: Sequence[Mapping[str, Any]],
        task: str,
        exited: Mapping[str, Any],
        agent: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any], str, list[Any]] | None:
        """The phase `task` is in under `parent`, its exit event and the marker that exit leaves, when it is not sent yet."""
        phase = self._phase(parent, task, agent)
        event = None
        if phase:
            event = (
                self._delivery_event(parent, phase, task)
                or self._exit_event(links, phase, task)
                or self._pull_event(parent, phase, task, agent)
            )
        if phase and event:
            sent = [phase["state"], phase["steps"], event]
            if exited.get(parent) != sent and (parent != BOARD or self._exit_refused.get(task) != sent):
                return phase, event, sent
        return None

    def _phase(self: TaskActor, parent: str, task: str, agent: dict[str, Any] | None = None) -> dict[str, Any] | None:
        """The phase `task` is in under lifecycle machine `parent`: the machine's placement, or the Board's lane, whose
        visit is told apart by when the task entered it (`since`, which a skill placement must not precede). A task
        working since before any placement of the phase machine, or since its final one, is in the initial phase."""
        if parent == self._feed.phase_machine:
            placed = self._feed.machine_task(parent, task)
            return self._unplaced(parent, placed, agent or self._feed.task(task, lean=True)) or placed
        if parent != BOARD:
            return self._feed.machine_task(parent, task)
        agent = agent or self._feed.task(task, lean=True)
        entered = derivation.entered(agent) if agent else 0.0
        return {"state": agent["state"], "steps": entered, "since": entered} if agent else None

    def _unplaced(
        self: TaskActor, parent: str, placed: Mapping[str, Any] | None, agent: dict[str, Any] | None
    ) -> dict[str, Any] | None:
        """The initial phase of a working task `parent` places nowhere, or finished with before the task's work began."""
        if not agent or agent["state"] != self._feed.roles.working:
            return None
        states = {state["id"]: state for state in self._feed.machines[parent]["states"]}
        entered = derivation.entered(agent)
        if standing(states, placed, entered):
            return None
        initial = next(name for name, state in states.items() if state["initial"])
        return {"state": initial, "steps": entered, "since": entered}

    def _delivery_event(self: TaskActor, parent: str, phase: Mapping[str, Any], task: str) -> str | None:
        """The event moving `task` to the delivery phase, once a delivery run started since it entered its phase."""
        if parent != self._feed.phase_machine or not (opening := self._feed.delivery_phase):
            return None
        run = self._feed.machine_task(opening, task)
        since = _entered_state(phase)
        steps = (run or {}).get("trail") or ()
        if not any(step["event"] == "DELIVER_STARTED" and step["at"] >= since for step in steps):
            return None
        return next(
            (
                move["event"]
                for move in self._feed.machines[parent]["transitions"]
                if move["source"] == phase["state"] != opening and move["target"] == opening
            ),
            None,
        )

    def _end_on_pulls(self: TaskActor, names: Iterable[str]) -> None:
        """Send the exit a change of pull requests leaves each of `names` due; none without a phase machine to move."""
        if self._feed.phase_machine not in self._links:
            return
        for name in names:
            try:
                self._exit_phase(name)
            except Exception:  # one task's failure leaves the others their exit and their derivation
                logger.exception("task actor: cannot send the phase exit of %s on its pull requests", name)

    def _pull_event(
        self: TaskActor, parent: str, phase: Mapping[str, Any], task: str, agent: dict[str, Any] | None
    ) -> str | None:
        """The outcome of a phase the task's pull requests report (`pulls`): once they are ready, and for `resolved`
        once none open holds an unresolved thread."""
        if parent != self._feed.phase_machine:
            return None
        state = next((each for each in self._feed.machines[parent]["states"] if each["id"] == phase["state"]), {})
        if not (pulls := state.get("pulls")):
            return None
        agent = agent or self._feed.task(task, lean=True)
        lanes = (self._feed.roles.working, self._feed.roles.review)
        if not agent or agent["state"] not in lanes or not derivation.delivery_ready(self._port, agent):
            return None
        unresolved = pulls == "resolved" and any(
            (record := self._record(url)) and record["state"] == "OPEN" and record["verdict"]["unresolved"]
            for url in self._own_prs(agent)
        )
        return None if unresolved else state["outcome"]

    def _phase_entry(self: TaskActor, agent: dict[str, Any]) -> tuple[str, float]:
        """The phase a working `agent` is in and when its last phase-final event moved it there, or its work visit began:
        a wake's self-loop on the phase machine (`HOLDER_RESUME`, `FEEDBACK`) is none."""
        machine = self._feed.phase_machine
        phase = self._phase(machine, agent["id"], agent) if machine and machine in self._feed.machines else None
        entered = derivation.entered(agent)
        return (phase["state"], max(entered, _entered_state(phase))) if phase else ("", entered)

    def _phase_frozen(self: TaskActor, name: str, since: float) -> float:
        """The seconds `name` was frozen, over every freeze lifted in the phase it entered at `since`."""
        mark = self._memory.of(name).get("phase_frozen") or (None, 0.0)
        return mark[1] if mark[0] == since else 0.0

    def _phase_due(self: TaskActor, agent: dict[str, Any]) -> float:
        """When a working `agent` has spent `phase_s` unfrozen in its phase."""
        since = self._phase_entry(agent)[1]
        return since + self._limits.phase_s + self._phase_frozen(agent["id"], since)

    def _count_freeze(self: TaskActor, agent: dict[str, Any], began: float) -> None:
        """Add the freeze just lifted, from `began`, to the frozen seconds of the phase `agent` is in."""
        name, since = agent["id"], self._phase_entry(agent)[1]
        lasted = max(0.0, self._wall() - max(began, since))
        self._memory.keep(name, phase_frozen=[since, self._phase_frozen(name, since) + lasted])

    def _exit_event(
        self: TaskActor, links: Sequence[Mapping[str, Any]], phase: Mapping[str, Any], task: str
    ) -> str | None:
        for link in links:
            placed = self._feed.machine_task(link["machine"], task) if link["state"] == phase["state"] else None
            if placed and placed["active"] >= _entered_state(phase) and link["exits"].get(placed["state"]):
                return self._route(link, task) or link["exits"][placed["state"]]
        return None

    def _sequence(self: TaskActor, agent: Mapping[str, Any]) -> Sequence[str]:
        """The phases of `agent` (`sequence_of`)."""
        return sequence_of(self._sequences, agent)

    def _route(self: TaskActor, link: Mapping[str, Any], task: str) -> str | None:
        """The event of the link's route to the phase after it in the sequence of `task` (its kind's row, else its type's), when the link draws one."""
        sequence = self._sequence(self._feed.task(task, lean=True) or {})
        following = sequence[sequence.index(link["state"]) + 1 :][:1] if link["state"] in sequence else ()
        return link.get("routes", {}).get(following[0]) if following else None


def _entered_state(phase: Mapping[str, Any]) -> float:
    """When a placement entered the state it is in: a placement names no entry time, so its trail's unbroken last steps
    in that state do; an unplaced phase names its `since`."""
    if "since" in phase:
        return phase["since"]
    stayed = takewhile(lambda step: step.get("state") == phase["state"], reversed(phase.get("trail") or ()))
    return min((step["at"] for step in stayed), default=0.0)
