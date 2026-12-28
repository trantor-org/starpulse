"""What the task actor does with its own failure: it is kept as a failed action run, which a policy's rule reacts to."""

from typing import TYPE_CHECKING, Any

from starpulse.actor.adapters.inbound.task_actor_shared import PASS, logger, note_unsettled
from starpulse.contracts.values.state_values import Role
from starpulse.event_log.outbox.stream import Unavailable
from starpulse.event_log.store.action_runs import ACTOR_FAULT, ActionRuns

if TYPE_CHECKING:  # annotation only
    from starpulse.actor.adapters.inbound.task_actor import TaskActor


class FaultsMixin:
    def _cut_by_stop(self: TaskActor, error: object) -> bool:
        return isinstance(error, Unavailable) and self._halted.is_set()

    def _is_closed(self: TaskActor, target: str) -> bool:
        roles = self._feed.roles
        return roles.roles.get(target) == Role.FINAL and target != roles.done

    def _no_move(self: TaskActor, lane: str, event: str, target: str | None) -> str:
        return (
            f"{lane} has no move for {event}" if target is None else f"{event} moves {lane} to {target}, a closed lane"
        )

    def _fault(self: TaskActor, agent: dict[str, Any], step: str, error: object) -> None:
        """Keep the failed `step` and `error` of the task as a failed run of kind `actor_fault`; a rule moves it. A fault
        is kept once: not again on another trigger, unless the store refused its run. A bus gone under a stopping actor
        is the stop's, not the task's: the next start derives it."""
        name, lane = agent["id"], agent["state"]
        if (this := PASS.get()) is not None:
            this.held = True  # the pass is cut short: a hold it did not reach still stands
        if self._cut_by_stop(error):
            logger.warning("task actor: %s at %s is left for the next start: %s", name, step, error)
            return
        fault = f"{step}: {error}"
        if self._memory.of(name).get("fault") == [lane, fault]:
            return
        self._unreserve(name)
        logger.error("task actor: fault on %s at %s: %s", name, step, error)
        if self._keep_failure(name, ACTOR_FAULT, fault):
            self._memory.keep(name, fault=[lane, fault])
        else:
            note_unsettled()  # a Waiting task's unchanged facts would otherwise skip the next trigger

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

    def _keep_failure(self: TaskActor, name: str, kind: str, reason: str) -> bool:
        """Keep a failure of `name` that no policy's action made as a failed run of `kind`. False when the store refused
        the run, so the caller leaves the failure to be kept again."""
        if self._log is None:
            return True
        try:
            ActionRuns(self._log.engine).fail(name, kind, reason)
        except Exception:
            logger.warning("task actor: the failure of %s was not kept", name, exc_info=True)
            return False
        return True
