"""The deadlines the task actor arms and what falls due at them."""

from collections.abc import Mapping
from datetime import datetime
from typing import TYPE_CHECKING, Any

from starpulse.actor.adapters.inbound import shared
from starpulse.actor.adapters.inbound.reading.pull_reader import AWAITS
from starpulse.actor.adapters.inbound.shared import (
    _PAUSED,
    _PHASE,
    _RESTARTED,
    _RETRY,
    _ROOM,
    _SILENT,
    _STARTED,
    _WINDOW,
)
from starpulse.actor.model import TaskTouched, Trigger, derivation
from starpulse.board.model import start_criteria
from starpulse.event_log.sessions import activity as session_activity
from starpulse.history.model.liveness import HARNESS

if TYPE_CHECKING:  # annotation only
    from starpulse.actor.adapters.inbound.task_actor import TaskActor


class DeadlinesMixin:
    def _stuck(self: TaskActor, agent: dict[str, Any]) -> tuple[str, ...]:
        """The dependencies that will not finish on their own: the Board holds no such task."""
        missing = self._missing(agent)
        return tuple(
            f"{dependency} is not on the board" for dependency in agent["dependencies"] if dependency in missing
        )

    def _missing(self: TaskActor, agent: dict[str, Any]) -> tuple[str, ...]:
        return derivation.missing(self._port, agent)

    def _cleared(self: TaskActor, dependency: str) -> bool:
        return derivation.cleared(self._port, dependency)

    def _derive_overdue(self: TaskActor, name: str) -> None:
        """Derive a task again at its own deadline, so a Waiting task passes it with no event to wake it."""
        if name.startswith(AWAITS):
            self.reads.lapsed(name)
            return
        if name.startswith(_STARTED):
            task = name.removeprefix(_STARTED)
            self._resume_unstarted(task)
            with self._lock:  # a loss held back while the start could still arrive is answered now
                if self._memory.has(task, "lost"):
                    self.touch([TaskTouched(task, Trigger.ON_IDLE, "holder lost")])
            self._resend_policy(task)
            return
        if name.startswith(_RESTARTED):
            self._restart_unstarted(task := name.removeprefix(_RESTARTED))
            self._end_dropped(task)  # a start nothing is left to make, behind any resume just queued
            self._resend_policy(task)
            return
        if name.startswith(shared._OWED):
            with self._lock:
                lane, again = self._retries.later.pop(name, ("", None))
            if again is not None:
                self._queue(lane, again)
            return
        if name.startswith(_PHASE):
            with self._lock:
                self._park_stalled_phase(name.removeprefix(_PHASE))
            return
        if name.startswith(_RETRY):
            task = name.removeprefix(_RETRY)
            with self._lock:
                again = self._retries.owed.pop(task, None)
            if again is not None:
                self._queue(task, again)
            return
        if name.startswith(_PAUSED):  # no event says an account reset: judge each pause and send its waiting start
            self.capacity_changed()
            return
        if name == _ROOM:
            self._room_armed = False
            self.capacity_changed()
            return
        if name.startswith(_WINDOW):
            self._window_ended(name.removeprefix(_WINDOW))
            return
        if name.startswith(_SILENT):
            self._hear_silence(name.removeprefix(_SILENT))
            return
        with self._lock:
            self.touch([TaskTouched(name, Trigger.ON_ALERT, "deadline")])

    def _resume_unstarted(self: TaskActor, name: str) -> None:
        """The bound on a dispatch's start fell: a harness trail still ending on the dispatch means its session never
        started, so the board restarts it once (`_restarted`) and moves the task to Needs attention naming the dispatch
        only when the restart's own start never came either. A session that sent a record since the dispatch is at work:
        one that claims its task mid-turn reports no start of its own."""
        with self._lock:
            agent = self._feed.task(name, lean=True)
            placed = self._feed.machine_task(HARNESS, name)
            last = ((placed or {}).get("trail") or [{}])[-1]
            if (
                agent is None
                or agent["state"] != self._feed.roles.working
                or last.get("event") != derivation.SESSION_DISPATCHED
            ):
                return
            if self._state is not None and session_activity.entry(self._state, name)["at"] > last["at"]:
                return
            session = (last.get("data") or {}).get("session", "")
            self._memory.keep(name, unstarted=session)  # its replay is not taken while the task is stuck on it
            if (
                self._idle is None
                or not self._has_due(name, "start_unheard")
                or self._restarted(name, agent, f"{derivation.unstarted_why(session, self._limits.attach_s)}; ")
            ):
                self._fail_start(
                    name,
                    derivation.unstarted_why(session, self._limits.attach_s),
                    "dispatch never started",
                    fault=derivation.DISPATCH_FAULT,
                )
                return
        self._send_restart(name)

    def _park_stalled_phase(self: TaskActor, name: str) -> None:
        """The phase deadline fell: a task still working, unfrozen, with no phase-final event for `phase_s` of unfrozen
        time is parked in Needs attention whatever its holder does, unless the holder's own park is in flight; a phase
        that moved on since the deadline was armed arms it again."""
        agent = self._feed.task(name, lean=True)
        if agent is None or agent["state"] != self._feed.roles.working or agent.get("frozen") or self._asking(name):
            return
        phase, since = self._phase_entry(agent)
        if (due := self._phase_due(agent)) > self._wall():
            self._deadlines.arm(_PHASE + name, due)
            return
        limit = self._limits.phase_s
        span = f"{limit / 3600:.0f} h" if limit % 3600 == 0 else f"{limit:.0f} s"
        entered = datetime.fromtimestamp(since, self._feed.zone).strftime("%Y-%m-%d %H:%M %Z")
        self._phase_fired[name] = due  # a park that does not land must not arm this past deadline again
        self._memory.keep(name, stuck=True)  # the bound holds in an open turn, so the park waits for none
        why = f"no phase-final event in {span} since it entered its {phase} phase at {entered}"
        if frozen := self._phase_frozen(name, since):
            why = f"{why}, {frozen / 3600:.1f} h frozen not counted"
        if lacking := self._phase_lacks(agent, phase):
            why = f"{why}; {lacking}"
        self._fail_start(name, why, "stalled in its phase", lifted_by=derivation.NO_PROGRESS_LIFTS)

    def _phase_lacks(self: TaskActor, agent: dict[str, Any], phase: str) -> str | None:
        """What `phase` still waits on: why the task's open pull requests are not ready, else an exit reached but not
        applied, else the exit its own machine has not reached; None for a phase no machine exits."""
        if reasons := derivation.unready(self._port, agent):
            return f"pull request not ready: {reasons}"
        machine = self._feed.phase_machine or ""
        links = self._links.get(machine, ())
        placed = self._phase(machine, agent["id"], agent) if links else None
        if placed and (event := self._exit_event(links, placed, agent["id"])):
            return f"the exit {event} was not applied to the phase"
        for link in links:
            if link["state"] == phase:
                return f"the {link['machine']} machine has not reached {' or '.join(link['exits'])}"
        return None

    def _rearm(self: TaskActor, name: str, memory: Mapping[str, Any] | None) -> None:
        """Arm a task's deadline from its row at start, with no derive. One that passed while the actor was down fires at
        once; one a derivation already read as passed (`deadline_passed` in the task's memory) is no new fact."""
        agent = self._feed.task(name, lean=True)
        if agent is None:
            return
        self._open.dates[name] = tuple(start_criteria.expect_dates(agent["start_criteria"]))
        if deadline := derivation.deadline(self._port, agent):
            memory = self._memory.of(name) if memory is None else memory
            if deadline[0] > self._wall() or memory.get("deadline_passed") != deadline[0]:
                self._deadlines.arm(name, deadline[0])

    def _arm_phase(self: TaskActor, name: str, agent: dict[str, Any]) -> None:
        """Time the phase of a working task from when it entered it; a task out of the working lane has none."""
        if agent["state"] != self._feed.roles.working or not self._feed.phase_machine or not derivation.entered(agent):
            self._deadlines.cancel(_PHASE + name)  # a task with no entry time has no phase to time
        elif (due := self._phase_due(agent)) != self._phase_fired.get(name):
            self._deadlines.arm(_PHASE + name, due)

    def _arm_silence(self: TaskActor, name: str, agent: dict[str, Any]) -> None:
        """Check a working task's session for silence one `silence_s` after it entered the lane, unless a check after that
        is armed; a task out of the working lane has none."""
        if self._state is None or self._idle is None or agent["state"] != self._feed.roles.working:
            self._deadlines.cancel(
                _SILENT + name
            )  # with no `state` bucket no activity is read, with no `idle` none is nudged
            return
        first = derivation.entered(agent) + self._limits.silence_s
        self._deadlines.arm(_SILENT + name, max(first, self._deadlines.due(_SILENT + name) or first))

    def _arm(self: TaskActor, name: str, agent: dict[str, Any]) -> None:
        """Arm the deadline wait of a task in a lane that waits on `past_deadline`, when its deadline is still ahead; drop it
        from the wait otherwise. Every derivation re-arms, so a re-park, a new `expect_by` or a dependency's lane
        change moves the deadline."""
        self._deadlines.cancel(name)
        self._arm_phase(name, agent)
        self._arm_silence(name, agent)
        if agent["state"] != self._feed.roles.working:
            self._deadlines.cancel(_STARTED + name)  # a resume's start bound ends with its working visit
        if agent["state"] not in self._timed_lanes:
            self._open.dates.pop(name, None)
            return
        self._open.dates[name] = tuple(start_criteria.expect_dates(agent["start_criteria"]))
        deadline = derivation.deadline(self._port, agent)
        if deadline and deadline[0] > self._wall():
            self._deadlines.arm(name, deadline[0])
        elif deadline:
            self._memory.keep(name, deadline_passed=deadline[0])
