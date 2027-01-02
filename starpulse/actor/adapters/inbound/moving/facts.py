"""The task actor's `TaskFacts` port: the pure derivation reads the board, the pull request store, the holder probe and
the actor's memory, and commands its effects, through the actor this adapter wraps."""

import logging
from collections.abc import Collection, Mapping, Sequence
from datetime import tzinfo
from functools import partial
from typing import TYPE_CHECKING, Any

from starpulse.actor.adapters.inbound.shared import _STARTED, note_unsettled
from starpulse.actor.model import derivation
from starpulse.actor.model.derivation import SessionEvent, StartFailure
from starpulse.board.model.bindings import said_by
from starpulse.board.model.writes import HELD, LaneRequest
from starpulse.event_log.sessions import tasks as session_tasks
from starpulse.machine_engine import DEFAULT_SLE
from starpulse.pulls.ports.stored_pulls import landed
from starpulse.sessions.checkpoint import refusal_of
from starpulse.sessions.identity import holds

if TYPE_CHECKING:
    from starpulse.actor.adapters.inbound.task_actor import TaskActor
    from starpulse.machine_engine.model.state_roles import StateRoles

logger = logging.getLogger("starpulse.actor.adapters.inbound.task_actor")

#: Seconds a judged event subject keeps its answer: a dead wait leaves Waiting at once, so a fix is seen within it.


class ActorFacts:
    """`TaskFacts` over one `TaskActor`'s feed, store, probes and bookkeeping."""

    def __init__(self, actor: TaskActor) -> None:
        self._actor = actor

    @property
    def roles(self) -> StateRoles:
        return self._actor._feed.roles

    @property
    def board_repo(self) -> str:
        return self._actor._board_repo

    def sle(self, lane: str) -> Mapping[str, int]:
        return self._actor._feed.roles.sles.get(lane, DEFAULT_SLE)

    def now(self) -> float:
        return self._actor._wall()

    def zone(self) -> tzinfo:
        return self._actor._feed.zone

    def render_approval(self) -> str:
        return self._actor._feed.render_approval

    def words(self, fact: str, lane: str) -> Mapping[str, Any]:
        return said_by(getattr(self._actor._watches, "words", {}), lane, fact)

    def record(self, url: str) -> dict[str, Any] | None:
        return self._actor._record(url)

    def head_pushed_at(self, url: str) -> float:
        """When the pull request's head was pushed, 0.0 while the forge can date none."""
        record, forge, log = self._actor._record(url), self._actor._forge_state, self._actor._log
        if record is None or forge is None or log is None:
            return 0.0
        return forge.head_pushed_at(record, log.history_time)

    def citers(self, repo: str, number: int) -> Collection[str]:
        return self._actor._feed.citers((f"change:github:{repo}:{number}",))

    def delivered(self, name: str) -> Sequence[str]:
        return (self._actor._feed.held(name, lean=True) or {}).get("delivered", ())

    def own_prs(self, agent: dict[str, Any]) -> list[str]:
        return self._actor._own_prs(agent)

    def awaits_merge(self, agent: dict[str, Any]) -> bool:
        return self._actor._awaits_merge(agent)

    def work_merged(self, agent: dict[str, Any]) -> bool | None:
        return self._actor._work_merged(agent)

    def merge_hold(self, agent: dict[str, Any]) -> str | None:
        return self._actor._merge_hold(agent)

    def unmerged_work(self, agent: dict[str, Any]) -> Mapping[str, dict[str, Any] | None] | None:
        return self._actor._unmerged_work(agent)

    def landed(self, record: dict[str, Any]) -> bool:
        return landed(self._actor._store, record)

    def memory(self, name: str) -> Any:
        return self._actor._memory.of(name)

    def request(self, agent: dict[str, Any]) -> LaneRequest | None:
        return self._actor._request(agent)

    def dependency_needs(self, name: str) -> Sequence[str]:
        try:
            return (self._actor._read(name) or {}).get("dependencyNeeds") or ()
        except Exception as error:
            logger.warning("task actor: cannot read the dependency needs of %s: %s", name, error)
            self.unsettled()  # the read can succeed with no fact of the task changing: the next start derives it again
            return ()

    def started(self, name: str) -> bool:
        return self._actor._started(name)

    def alive(self, name: str) -> bool | None:
        try:
            return self._actor._alive(name)
        except Exception as error:
            note_unsettled()
            logger.warning("task actor: the holder of %s was not probed: %s", name, error)
            return None

    def owns_failure(self, name: str) -> bool:
        return self._actor._owns_failure(name)

    def mid_turn(self, name: str) -> bool:
        return self._actor._marked(name, "turn_open")

    def main_green(self) -> str | None:
        return self._actor.reads.main_green()

    def is_open(self, name: str) -> bool:
        return self._actor._feed.is_open(name)

    def has_ended(self, name: str) -> bool:
        return bool(self._actor._feed.finished([name]))

    def task_id(self, key: str) -> str:
        return self._actor._feed.current_id(key)

    def resolved_subject(self, alert: str) -> str:
        return self._actor._resolved_subject(alert)

    def is_archived(self, name: str) -> bool:
        return self._actor._feed.is_archived(name)

    def task(self, name: str) -> dict[str, Any] | None:
        return self._actor._feed.task(name, lean=True)

    def open_dependencies(self) -> list[dict[str, Any]]:
        return self._actor._feed.open_tasks({"dependencies"})

    @property
    def delivery_phase(self) -> str | None:
        return self._actor._feed.delivery_phase

    def machine_task(self, phase: str, name: str) -> dict[str, Any] | None:
        return self._actor._feed.machine_task(phase, name)

    def delivering(self, name: str) -> bool:
        return self.delivery_running(name) or self._actor._commit_unpushed(name)

    def delivery_running(self, name: str) -> bool:
        return self._actor._arm_run_end(name)

    def phases(self) -> list[str]:
        return sorted({phase for sequence in self._actor._sequences.values() for phase in sequence})

    def waiting_on(self, agent: dict[str, Any]) -> str | None:
        return self._actor._gate.waiting_on(agent)

    def heard(self, name: str) -> Sequence[str]:
        return self._actor._watching.heard.get(name, ())

    def session(self, name: str) -> SessionEvent | None:
        return self._actor._session_of(name)

    def holder(self, name: str) -> str:
        return self._actor._holder(name)

    def recorded(self, name: str) -> str:
        return self._actor._feed.recorded_assignee(name)

    def refused(self, name: str, session: str, *, taken: bool) -> None:
        """Settle the row a refused dispatch of `session` made live, once, unless the record names its conversation: it
        is ended here, and a session the board started is turned away (`PolicyActions.turn_away`)."""
        actor, feed = self._actor, self._actor._feed
        with actor._memory.batched():  # one write: a server stopped between two would lose the turning away
            if not actor._newly(name, "dispatch_refused", session) or holds(
                self.recorded(name), session, feed.continuation(name)
            ):
                return
            if actor._policy is None or session_tasks.opened_by(feed.engine, session) is None:
                session_tasks.released(feed.engine, name, session)
                return
            pending = actor._memory.of(name).get("turning_away") or {}
            actor._memory.keep(name, turning_away={**pending, session: taken})
        actor._turn_away(name, session, taken)

    def restarting(self, agent: dict[str, Any]) -> bool:
        """Whether a client is restarting the task's holder, whose loss is then dropped. A kept checkpoint with no stop
        heard yet begins the restart here, bounded, as a client may never stop the session."""
        actor, name = self._actor, agent["id"]
        holder = self.holder(name)
        unheard = holder and not actor._memory.has(name, "restarting")
        if unheard and actor._restart_checkpoint(name):
            actor._restart_began(name, holder)
        if not actor._memory.has(name, "restarting"):
            return False
        seen = actor._session_of(name)  # the stop is answered: a later start leaves no loss behind
        actor._memory.keep(
            name,
            lost=None,
            resume_held=None,
            unreachable=None,
            **({"lost_answered": seen.seq} if seen else {}),
        )
        return True

    def holds(self, name: str, session: str) -> bool:
        return holds(self.holder(name), session, self._actor._feed.continuation(name))

    def holder_gone(self, name: str) -> bool:
        return bool(self._actor.gone_holder(name))

    def journal(self, name: str, text: str, warning: bool = False) -> None:
        if self._actor._newly(name, "journaled", text):
            (logger.warning if warning else logger.info)("task actor: %s", text)

    def progress(self, agent: dict[str, Any]) -> tuple[Any, ...]:
        return self._actor._progress(agent)

    def lost_answered(self, name: str) -> int:
        return self._actor._memory.of(name).get("lost_answered", 0)

    def hold_resume(self, name: str, awaited: dict[str, Any], unreachable: bool) -> None:
        logger.info("task actor: %s has no live session and its resume waits for an awaited event", name)
        self._actor._memory.keep(
            name, awaited=awaited, resume_held=True, lost=True, unreachable=True if unreachable else None
        )
        self._actor._arm_run_end(name)

    def settle_answered(self, name: str) -> tuple[int, float]:
        return tuple(self._actor._memory.of(name).get("settle_answered") or (0, 0.0))

    def forget_nudges(self, name: str) -> None:
        self._actor._memory.keep(name, resumes=None, restarted=None, restart=None, awaited=None)

    def idle_hooked(self) -> bool:
        return self._actor._idle is not None

    def wakes_release(self, agent: Mapping[str, Any], target: str) -> bool:
        policy = self._actor._policy
        return policy is not None and policy.wakes_release(agent, str(agent["state"]), target)

    def passes_over(self, agent: Mapping[str, Any], target: str) -> bool:
        policy = self._actor._policy
        return policy is not None and policy.passes_over(agent, str(agent["state"]), target)

    def awake(self, name: str) -> bool:
        return self._actor._woke(name)

    def awaiting(self, agent: dict[str, Any], lenses: bool = True, bounded: bool = False) -> dict[str, Any] | None:
        return self._actor._awaits(agent, lenses=lenses, bounded=bounded)

    def start_owed(self, agent: dict[str, Any]) -> bool:
        actor = self._actor
        if actor._policy is None:
            return False
        # a start later than a session's is overdue: it holds no stop, and the silence check finds the holder refused
        overdue, entered = self.now() - actor._limits.attach_s, derivation.entered(agent)
        released = entered > overdue and self.left_lane(agent["id"]) == self.roles.waiting
        return actor._policy.owes_start(agent["id"], max(entered, overdue), entered if released else None)

    def hold_start(self, name: str) -> None:
        # a start that never comes, or whose command fails, is no event: the settle is read again once it is overdue
        actor = self._actor
        actor._owe(name, "start owed", partial(actor._end_run, name), actor._limits.attach_s)

    def hold_await(self, name: str, awaited: dict[str, Any]) -> None:
        self._actor._memory.keep(name, awaited=awaited, resume_held=None, unreachable=None, busy=None)

    def busy(self, name: str) -> bool:
        return self._actor._memory.has(name, "busy")

    def left_lane(self, name: str) -> str:
        return str(self._actor._memory.of(name).get("left") or "")

    def answer_spent(self, name: str, key: str) -> bool:
        return self._actor._memory.of(name).get("spent_answer") == key

    def answered_since(self, name: str, at: float) -> bool:
        return self._actor.answered_since(name, at)

    def ended_unproved(self, agent: dict[str, Any]) -> bool | None:
        return self._actor._ended_unproved(agent)

    def nudge_key(self, agent: dict[str, Any]) -> tuple[Any, ...]:
        return self._actor._nudge_key(agent)

    def resumes(self, name: str, key: tuple[Any, ...]) -> int:
        return self._actor._memory.resumes(name, key)[1]

    def phase_resumes(self, agent: dict[str, Any]) -> tuple[str, int]:
        phase, since = self._actor._phase_entry(agent)
        mark = self._actor._memory.of(agent["id"]).get("phase_resumes") or (None, 0)
        return phase, mark[1] if mark[0] == since else 0

    @property
    def phase_resume_limit(self) -> int:
        return self._actor._limits.phase_resumes

    def wait_ended(self, name: str) -> bool:
        return self._actor._memory.has(name, "awaited")

    def starting(self, name: str) -> bool:
        return self._actor._deadlines.due(_STARTED + name) is not None

    def refusal(self, name: str) -> str:
        return refusal_of(self._actor._memory.of(name))

    def nudged_at(self, name: str) -> float | None:
        return self._actor._memory.of(name).get("nudged")

    def fault_seen(self, agent: dict[str, Any]) -> str:
        return self._actor._fault_seen(agent["id"], agent)

    def start_failure(self, name: str) -> StartFailure | None:
        return self._actor._start_failures.get(name)

    def deploy_event(self) -> str:
        return self._actor._deployed

    def unsettled(self) -> None:
        note_unsettled()

    def note_hold(self, agent: dict[str, Any], reasons: tuple[str, ...], prefix: str = HELD) -> None:
        self._actor._note_hold(agent, reasons, prefix)

    def untime_merge(self, name: str, record: Mapping[str, Any]) -> None:
        received = self._actor._store.merge_webhook_at(record["repo"], record["number"])
        self._actor._memory.keep(name, receipt_timed=received)  # the write reads this receipt as already timed

    def keep_fields(self, name: str, values: Mapping[str, Any]) -> None:
        """Store the fields a move condition read, over those stored before; None drops one."""
        held = self._actor._memory.of(name).get("fields") or {}
        kept = {field: value for field, value in {**held, **values}.items() if value is not None}
        self._actor._memory.keep(name, fields=kept or None)

    def pin_held(self, name: str, on: bool) -> None:
        self._actor._memory.keep(name, pin_held=True if on else None)
