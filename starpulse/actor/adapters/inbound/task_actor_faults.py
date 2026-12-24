"""What the one write does with a failed action: the task goes to Needs attention with the failure, or the failure is published."""

from typing import TYPE_CHECKING, Any

from starpulse.actor.adapters.inbound.task_actor_shared import ACTOR, PASS, logger
from starpulse.actor.model.derivation import FAULT, FAULT_NEXT
from starpulse.board.model.writes import moved_by
from starpulse.event_log import events as machine_events
from starpulse.event_log.stream import Unavailable
from starpulse.pulls.model import actor_faults

if TYPE_CHECKING:  # annotation only
    from starpulse.actor.adapters.inbound.task_actor import TaskActor

lazy from starpulse.contracts.operator_ask import unasked


class FaultsMixin:
    def _cut_by_stop(self: TaskActor, error: object) -> bool:
        return isinstance(error, Unavailable) and self._halted.is_set()

    def _is_closed(self: TaskActor, target: str) -> bool:
        roles = self._feed.roles
        return roles.roles.get(target) == "final" and target != roles.done

    def _no_move(self: TaskActor, lane: str, event: str, target: str | None) -> str:
        return (
            f"{lane} has no move for {event}" if target is None else f"{event} moves {lane} to {target}, a closed lane"
        )

    def _fault(self: TaskActor, agent: dict[str, Any], step: str, error: object) -> bool:
        """Move the task, naming the failed `step` and `error`, to Needs attention through its fault event, and say whether it
        moved now; with no such move the machine allows, the failure is published (`_unmoved`) and the task keeps its lane.
        A fault is written once: not again on another trigger, and a board write of it that fails is logged and counted
        only. A bus gone under a stopping actor is the stop's, not the task's: the next start derives it."""
        name, lane = agent["id"], agent["state"]
        if (this := PASS.get()) is not None:
            this.held = True  # the pass is cut short: a hold it did not reach still stands
        if self._cut_by_stop(error):
            logger.warning("task actor: %s at %s is left for the next start: %s", name, step, error)
            return False
        fault = f"{step}: {error}"
        if self._memory.of(name).get("fault") == [lane, fault]:
            return False
        self._memory.keep(name, fault=[lane, fault])
        self._unreserve(name)
        logger.error("task actor: fault on %s at %s: %s", name, step, error)
        return self._write_fault(agent, fault)

    def _fault_event(self: TaskActor, lane: str) -> str | None:
        """The event that moves a task of `lane` to Needs attention for a fault: `ACTOR_FAULT` when the machine names it
        for `lane`, else the first event the machine draws from `lane` into its attention state, whatever it calls it."""
        return self._event_into(lane, self._feed.roles.attention, "ACTOR_FAULT")

    def _event_into(self: TaskActor, lane: str | None, target: str | None, named: str) -> str | None:
        """The event that moves a task of `lane` to `target`: `named` when the machine names it for `lane`, else the
        first one it draws, whatever it calls it."""
        if (lane, named) in self._moves:
            return named
        return next(
            (
                event
                for (source, event), to in self._moves.items()
                if source == lane and to == target and ":" not in event
            ),
            None,
        )

    def _unmoved(self: TaskActor, name: str, reason: str) -> None:
        """Publish the failure of `name` on the `task-actor` machine when no move to Needs attention carries it, as
        `ACTOR_FAULT_UNMOVED`; the task keeps its lane."""
        if self._log is not None:
            machine_events.publish(
                actor_faults.MACHINE,
                machine_events.ACTOR_FAULT_UNMOVED,
                actor=ACTOR,
                task=name,
                data={"reason": reason},
                log=self._log,
            )

    def _write_fault(self: TaskActor, agent: dict[str, Any], fault: str) -> bool:
        """Move the task to Needs attention through its fault event with `fault` as its reason, and say whether it moved;
        a machine with no such move leaves the task and publishes the failure. A task already there keeps its lane and its
        stored ask, and gets the reason as a comment."""
        name, lane = agent["id"], agent["state"]
        event = self._fault_event(lane)
        if event is None:
            self._unmoved(name, fault)
            return False
        reason = f"{FAULT} {fault}"
        dependencies = tuple(agent.get("dependencies", ()))
        if dependencies:  # a fault drops the wait: the reason names them
            reason += f" (was waiting on {', '.join(dependencies)})"
        target = self._moves[(lane, event)]
        changes: dict[str, Any] = {}
        if target != lane:
            changes["status"] = target
            if target == self._feed.roles.attention:
                changes["stuck"] = {"ask": unasked(f"{reason}\n{FAULT_NEXT}"), "lifted_by": []}
            if dependencies:
                changes["dependencies"] = []
        with moved_by(event):
            written = self._apply(name, changes, f"{reason}\n{FAULT_NEXT}")
        if not written.ok:
            logger.warning("task actor: the fault of %s was not written: %s", name, written.output)
            self._refused_by(written)
            self._unmoved(name, f"{fault}: not written: {written.output}")
            return False
        if target != lane:
            self._memory.keep(name, fault=None)
        return target != lane
