"""An idle holder: its nudges, wakes, failed starts and the answers it follows."""

from collections.abc import Callable, Generator, Mapping
from contextlib import contextmanager
from datetime import datetime, tzinfo
from functools import partial
from typing import TYPE_CHECKING, Any

from starpulse.actor.adapters.inbound.shared import (
    _ONE_TRY,
    _SILENT,
    ACTOR,
    BOARD,
    HOLDER_RESUME,
    logger,
    note_unsettled,
)
from starpulse.actor.adapters.outbound.task_memory import digest
from starpulse.actor.application.commands.policy_actions import SILENCE_RECORDED, Due
from starpulse.actor.model import TaskTouched, Trigger, derivation
from starpulse.actor.model.derivation import START_FAULT, StartFailure
from starpulse.actor.model.move_rules import watches_field
from starpulse.actor.ports.board_reads import LaneRequestReads
from starpulse.board.model.acceptance import open_criteria, resolved
from starpulse.board.model.writes import LaneRequest
from starpulse.contracts.sessions.signals import waiting
from starpulse.contracts.tasks.operator_ask import chat_line
from starpulse.contracts.values.task_values import LiftName
from starpulse.event_log.asks import prompted, start_requests, usage_limits
from starpulse.event_log.log import events as machine_events
from starpulse.event_log.sessions import activity as session_activity
from starpulse.event_log.sessions import lines as session_lines
from starpulse.event_log.sessions import tasks as session_tasks
from starpulse.event_log.tasks.incident_scope import INCIDENT_LABEL
from starpulse.event_log.tasks.incident_scope import finders as finders_of
from starpulse.history.model.liveness import Waits, held
from starpulse.machine_engine.model.phase import phase_machine
from starpulse.sessions.checkpoint import refusal_of
from starpulse.sessions.ports.session import SessionRefused

if TYPE_CHECKING:  # annotation only
    from starpulse.actor.adapters.inbound.task_actor import TaskActor
    from starpulse.contracts.tasks.operator_ask import Lift
    from starpulse.event_log.log.event_log import EventLog
lazy from starpulse.sessions.identity import held_tasks, holds

_REFUSAL_CHARS = 300
#: How often lines whose prompt's session ended with no start reported are put in another with nothing else to start it.
_PROMPTED_AGAIN = 1
#: The sent row of an answer that kept its task in Needs attention.
_HELD_ANSWER = "held_answer"
#: Said on a task whose answer no rule delivers.
_UNRULED_ANSWER = "No rule of the policy delivers answers, so no session was told of this one."


class HolderUnreachable(ValueError):
    """The idle hook's resume reached no session: a retry on the next settle wakes no one, and none may come."""


def _refusal_step(refusal: str) -> str:
    return f"{refusal[:_REFUSAL_CHARS]}; fix it and push"


def _last_wait(late: Mapping[str, Any] | None, call: float | None, background: float | None, zone: tzinfo) -> str:
    """What a silent session was last waiting on: the checks past their bound, else its tool call or background command
    that stopped holding, else nothing."""
    if late:
        return f"the checks of pull request #{late['pr']}"
    for at, what in ((call, "a tool call started"), (background, "a background command last active")):
        if at is not None:
            return f"{what} at {datetime.fromtimestamp(at, zone):%H:%M %Z}"
    return "nothing"


_CRITERION_CHARS = 200
#: The machine a pull request's head checks move, and its state while a required check has not reported.
_CHECKS, _PENDING = "pr-checks", "pending"
#: How long a session silent since its nudge keeps its task in the working lane.
_NUDGE_ANSWER_S = 1200.0


class HolderIdleMixin:
    def _init_holder_idle(
        self,
        resume: Callable[..., object] | None,
        background_at: Callable[[str], float | None],
        helpers_running: Callable[[str], bool],
        log: EventLog | None,
        requests: LaneRequestReads | None,
    ) -> None:
        if log is not None and requests is None:  # it would drop each move a session asks for, saying nothing
            raise ValueError("a task actor over a log needs `requests`, the reads of the lane requests in it")
        #: Starts, or reuses, the session a task resumes on; the actor's own resume and a policy's `wake` call it.
        self._resumer = resume
        #: When the background command the session holding a task runs last wrote its output, None when it runs none.
        self._background_at = background_at
        #: Whether a background helper a session launched still runs, for a harness whose `Stop` input names none.
        self._helpers_running = helpers_running
        #: The request each task asks the actor to carry out, read from its History.
        self._requests = requests
        #: The `answer` rule a restart raised, per task, for the start it is making to submit the answer under.
        self._answers_raised: dict[str, Due] = {}

    def events_handed(self: TaskActor) -> None:
        """The follower's callback for the events the bridge handed over: each task's are sent in its own turn."""
        if self._state is None:
            return
        for name in start_requests.handed(self._state):
            self.queued(name, partial(self._send_handed, name))

    def _send_handed(self: TaskActor, name: str) -> None:
        """Make the one session start for the events of `name`'s ended session, which `_start_session_of` prompts it
        with. A task not worked or reviewed holds them for whichever session works it next. A frozen or finished task's
        are dropped, as are a former holder's never held so, while another session runs the task or it is not worked or
        reviewed. Lines held so are no news: a holder still asleep once its task is worked or reviewed again, its release
        passed over, gets them at its next wake or with a newer one. A restart under way is waited out, and a start that
        failed keeps them for the next. Those in a prompt stay until its session reports a start; one that ended first
        is sent them once more."""
        self._take_back_question(name)
        if self._state is None or (row := start_requests.handed_of(self._state, name)) is None:
            return  # sent with a start made since this call was queued
        prompt = prompted.of(self._state, name)
        with self._lock:
            agent = self._feed.task(name, lean=True)
            restarting = self._under_restart(name)
        roles = self._feed.roles
        holder = agent.get("assignee") if agent else None
        held = row.get("held")
        # lines put in a prompt are the task's, whichever session its start made
        former = not held and not prompt and not holds(holder, row["session"], self._feed.continuation(name))
        staffed = agent is not None and roles.staffed(agent["state"])
        if (
            agent is None
            or agent.get("frozen")
            or roles.finished(agent["state"])
            or (former and (not staffed or self._alive(name)))
        ):
            start_requests.handed_sent(self._state, name, row["lines"])
            prompted.keep(self._state, name, None)
        elif not staffed:  # its session stays closed, or is given nothing to read
            if held != row["lines"]:  # written once for each change: each write of the row is heard back here
                start_requests.hold_handed(self._state, name)
        elif restarting:
            self._retry_later(name, lambda: self._send_handed(name))
        elif (
            prompt
            and prompted.carries(prompt, row["lines"])
            and (prompt["tries"] > _PROMPTED_AGAIN or self._in_prompt(name, prompt, row["lines"]))
        ):
            return  # in a live prompt, or sent again already: the task's next start carries them
        else:
            # a running session only takes its lines: that is a delivery, and no restart
            due = None if self._port.alive(name) is True else "events"
            waited = isinstance(held, dict) and row["lines"].items() <= held.items()
            if not (due and waited and self._memory.of(name).get("passed_over") == holder):
                self._resume(name, lambda: self._send_handed(name), cause=row["reason"], due=due)

    def _in_prompt(self: TaskActor, name: str, prompt: Mapping[str, Any] | None, lines: Mapping[str, str]) -> bool:
        """Whether a session that runs holds `lines` of `name` in its prompt: the holder the prompt names, not ended."""
        if prompt is None or not prompted.carries(prompt, lines) or self._port.alive(name) is not True:
            return False
        with self._lock:
            agent = self._feed.task(name, lean=True)
        holder = agent.get("assignee") if agent else None
        session = prompt.get("session", "")
        return session not in prompt.get("ended", {}) and holds(holder, session, self._feed.continuation(name))

    def _answer_notice(self: TaskActor, name: str) -> str:
        at = datetime.fromtimestamp(self._wall(), self._feed.zone).strftime(
            "%H:%M:%S"
        )  # tells two answers' wakes apart
        return f"Operator answer recorded at {at}: read it with `board_task` of {name} and act on it"

    def _wake_answered(self: TaskActor, name: str) -> None:
        with self._lock:
            agent = self._feed.task(name, lean=True)
        # delivery drops a parked task's resume, unless it says the answer left the task parked
        held = {"held_answer": "true"} if agent and derivation.held_answer(agent) else {}
        if not (due := self._raise_due(name, "answer", self._answer_notice(name))):
            self._unruled_answer(name)
            return
        if due.words and not self._wake_holder(name, HOLDER_RESUME, due.words, **held):
            due.dropped()
            logger.warning("task actor: the log refused the answer wake of %s: its holder was not told", name)
            self._retry_later(name, lambda: self._wake_answered(name))  # until the log takes it, never again after
            return
        due.ended(None)
        with self._lock:
            self._memory.keep(name, answer_due=None)
        self._count_answer(name)
        self._send_held(name)

    def _unruled_answer(self: TaskActor, name: str) -> None:
        """Owe the answer of `name` no more, as no rule delivers it, and say so once on the task."""
        with self._lock:
            agent = self._feed.task(name, lean=True)
            self._memory.keep(name, answer_due=None, revive=None)
            new = self._newly(name, "unruled_answer", derivation.answer_key(agent) if agent else None)
        if new:
            self._say_unruled(name)
        self._send_held(name)

    def _say_unruled(self: TaskActor, name: str) -> None:
        self._apply(name, {}, _UNRULED_ANSWER, again=lambda: self._say_unruled(name))

    def _send_held(self: TaskActor, name: str) -> None:
        """Send the event lines held while `name` was parked to the session its answer or its move out finds alive,
        which no start carries them to. Queued, so it follows that session's wake."""
        if self._idle is not None:  # with no way to start a session there is none to send them with
            self.queued(name, partial(self._send_handed, name))

    def _count_answer(self: TaskActor, name: str) -> None:
        # the operator's answer is the holder's one try at this progress: its silence after it draws no nudge, only the park
        with self._lock:
            if agent := self._feed.task(name, lean=True):
                self._count_nudge(name, self._nudge_key(agent))

    def _follow_answer(self: TaskActor, name: str, section: str) -> None:
        """Tell an answered task's holder of the answer its `section` carries: a live one, or one whose liveness cannot be
        read, is woken, and a task whose holder ended gets a session through start unless an open `global` incident holds it, the
        answer being progress no earlier resume answered. One whose user stopped it is instead given the answer as their
        own prompt by that start (`_submit_answer`). One citing the holder's own session tells nobody."""
        with self._lock:
            blocked = bool(self._covering_blockers(name))
        with self._lock:
            agent = self._feed.task(name, lean=True)
        if agent and (holder := self._holder(name)) and holder == derivation.answer_session(agent):
            with self._lock:
                self._memory.keep(name, answer_due=None)
            self._send_held(name)
            return
        self._owe_answer(name)
        stopped = self._stopped(name)
        told_running = not stopped and self._wakes_answered(name)
        if not self._has_due(name, "answer", restarts=not told_running):
            if due := self._raise_due(name, "answer", self._answer_notice(name)):  # a rule that only messages
                due.ended("its session has ended, which only a `wake` rule restarts")
            self._unruled_answer(name)
            return
        if stopped:
            self._submit_answer(name)
            return
        if told_running:
            self._wake_answered(name)
            return
        with self._lock:
            self._memory.keep(name, answer_due=None)
        if blocked:
            self._unsend_held_answer(name)
            return
        self._revive_answered(name)

    def _owe_answer(self: TaskActor, name: str) -> None:
        # kept before the stop is read, which can take seconds: the next actor sends an answer this one was cut off on
        if self._idle is not None and self._session_restarts is not None:
            with self._lock:
                self._memory.keep(name, answer_due=True)

    def _unsend_held_answer(self: TaskActor, name: str) -> None:
        with self._lock:  # a held answer moved nothing: a later derivation of the task tells of it
            self._unsend_row(name, _HELD_ANSWER)

    def _revive_answered(self: TaskActor, name: str) -> None:
        with self._lock:  # a `revive` waits for room across the record change telling of the move
            self._memory.keep(
                name, resumed=None, resumes=None, reopened=None, revive=True, resume_held=True, unreachable=True
            )
        self._lose(name, unreachable=True)

    def _wakes_answered(self: TaskActor, name: str) -> bool:
        """Whether an answered task's open holder hears the answer with no line for its move: by the answer's wake, or,
        when its user stopped it, by the prompt that submits the answer."""
        return self._idle is None or self._port.alive(name) is not False

    def _pass_over_release(self: TaskActor, name: str, source: str, target: str) -> bool:
        """Whether the move releases `name` from waiting and no wake rule takes it: its holder then hears no line for the
        move, its session stays as the wait left it, and it is remembered so no held lines restart it."""
        roles = self._feed.roles
        if source != roles.waiting or not roles.staffed(target):
            return False
        released = self._feed.task(name, lean=True)
        if released is None or not self._port.passes_over(released, target):
            return False
        self._memory.keep(name, passed_over=released.get("assignee"))
        return True

    def _stopped(self: TaskActor, name: str) -> str:
        """The session holding `name` that its user stopped, empty when none did or none can be started."""
        if self._idle is None or self._session_restarts is None or not (holder := self._holder(name)):
            return ""
        return self._session_restarts.stopped(holder, self._feed.continuation(name))

    def _submit_answer(self: TaskActor, name: str) -> None:
        """Start the resume that submits the answer owed to `name`'s stopped session: a running one is ended first, as
        a session takes a prompt of its user's only as it launches, and an ended one is resumed once there is room. One
        busy, or that does not end, is tried again; one its user wrote to meanwhile takes the answer in its inbox. An
        open `global` incident holds the answer, still owed, for the task's next session start."""
        sessions, holder = self._session_restarts, self._holder(name)
        if sessions is None or not self._memory.of(name).get("answer_due"):
            return
        running = sessions.running(holder, self._feed.continuation(name))
        with self._lock:
            blocked = bool(self._covering_blockers(name))
        if not self._stopped(name):
            with self._lock:
                self._memory.keep(name, answer_due=None)
            if running is not None:
                self._wake_answered(name)
            elif blocked:
                self._unsend_held_answer(name)
            else:
                self._revive_answered(name)
            return
        if blocked:
            self._unsend_held_answer(name)
            return
        if not self._has_due(name, "answer", restarts=True):
            self._unruled_answer(name)
            return
        if running is None:
            self._revive_answered(name)
            return

        def again() -> None:
            self._submit_answer(name)

        if self._busy_since_stopped(name, running):
            self._retry_later(name, again)
            return
        with self._lock:
            self._restart_began(name, holder)  # its end is no loss of the holder
        try:
            sessions.stop(running)
        except SessionRefused as refused:
            logger.warning("task actor: %s's stopped session did not end: %s", name, refused)
            with self._lock:
                self._memory.keep(name, restarting=None, resumed=None)
            self._retry_later(name, again)
            return

        def resume() -> None:
            self._resume(name, resume, cause="operator_answer")

        resume()

    def _send_answer(self: TaskActor, name: str, start: Callable[..., object]) -> bool:
        """Have `start` submit the answer owed to `name`'s stopped session, its words as the user's prompt, led by the
        task so none reads as a command. False when none is owed, or its user has written to it since, when the answer
        goes to its inbox after that start."""
        if not self._memory.of(name).get("answer_due"):
            return False
        with self._lock:
            agent = self._feed.task(name, lean=True)
        session, answer = self._stopped(name), derivation.answer_key(agent) if agent else None
        raised = self._answers_raised.get(name)
        if session and answer:
            due = raised or self._raise_due(name, "answer", self._answer_notice(name))
            if not (due and due.wakes):
                if due:
                    due.ended("only a `wake` rule submits an answer to a stopped session")
                self._unruled_answer(name)
                return False
            try:
                start(name, answer=f"{name}: {answer}", reopen=session)
            except Exception as error:
                if start_requests.moot(str(error)) or start_requests.transient(str(error)):
                    due.dropped()
                else:
                    due.ended(str(error))
                raise
            due.ended(None)
        with self._lock:
            self._memory.keep(name, answer_due=None)
        if not (session and answer):
            if answer and raised:  # its user wrote to the session, and the start's own words tell of the answer
                self._count_answer(name)
            elif answer:  # its user wrote to the session: the answer goes to its inbox
                self.queued(name, partial(self._wake_answered, name))
            return False
        self._count_answer(name)
        self._send_held(name)
        return True

    def _tell_held_answer(self: TaskActor, agent: dict[str, Any]) -> None:
        """Follow, once, an answer that keeps its task in Needs attention (`held_answer`): no move tells of it."""
        name = agent["id"]
        if (answer := derivation.held_answer(agent)) and self._sent_row(
            name, _HELD_ANSWER, (answer["evidence"], answer["ask"])
        ):
            self._queue(name, partial(self._follow_answer, name, answer["evidence"]))

    def _tell_question(self: TaskActor, name: str) -> None:
        """Send the open question on `name` to its running session, once per stay in Needs attention, for the agent to
        write in its chat: the board's own, or anyone's to a session newly started for the parked task. With no running
        session it goes to the one reopened."""
        with self._lock:
            agent = self._feed.task(name, lean=True)
        if self._log is None or agent is None or agent.get("frozen") or agent["state"] != self._feed.roles.attention:
            return
        stay, had = self._memory.of(name).get("parked_start") or (None, [])
        newly = stay == derivation.entered(agent)
        if not ((agent.get("stuck") or newly) and (ask := derivation.unanswered(agent))):
            return  # no question to send: its holder is not read
        # only a session known to run and typed to: the bridge passes any other's line as its prompt. One stopped on its
        # usage limit reads none: the session that replaces it is sent the question
        if not (holder := self._holder(name)) or self._port.alive(name) is not True or not self._takes_typed(holder):
            return
        if self._limit_stop(name):
            return
        if not agent.get("stuck") and (holder in had or (self._memory.of(name).get("asked") or [None])[0] == stay):
            return  # its conversation holds the question, or it was already sent one this stay
        line, entered = chat_line(name, ask), derivation.entered(agent)

        def sent() -> bool:
            prior = self._memory.of(name).get("asked")
            return bool(prior) and prior[0] == entered and prior[-1] == line

        if sent():
            return
        due = self._raise_due(name, "question", line)
        words = due.words if due else ""
        # the words published are what a handed-back line is known by, the question what it is not asked again by
        asked = [entered, words, line] if words and words != line else [entered, line]
        with self._lock:  # one send, and no other write of the memory lost
            self._feed.repin()  # a pass pins its rows, and it may have been answered while its holder was asked about
            now = self._feed.task(name, lean=True)
            stands = now is not None and not now.get("frozen") and now["state"] == self._feed.roles.attention
            if (
                stands
                and derivation.unanswered(now) == ask
                and derivation.entered(now) == entered
                and not sent()
                and (not words or session_lines.publish(self._log, holder, words))
            ):
                self._memory.keep(name, asked=asked, **({"question_turn": True} if words else {}))
                if due:
                    due.ended(None)
                return
        if due:
            due.dropped()

    def _take_back_question(self: TaskActor, name: str) -> None:
        """Take the question out of the lines the bridge handed back for an ended session, whatever became of the task
        since: a start that carried it would pass it as a prompt. One still open is sent again."""
        if self._state is None or (row := start_requests.handed_of(self._state, name)) is None:
            return
        with self._lock:
            if not (asked := self._memory.of(name).get("asked")):
                return
            if not (found := {subject: text for subject, text in row["lines"].items() if text == asked[1]}):
                return
            start_requests.handed_sent(self._state, name, found)
            self._memory.keep(name, asked=[None, asked[1]])  # unsent, and still known if handed back again
        self.queued(name, partial(self._tell_question, name))

    def _holder(self: TaskActor, name: str) -> str:
        return str((self._read(name) or {}).get("assignee") or "")

    def _covering_blockers(self: TaskActor, name: str) -> list[str]:
        """The owner of each open `global` incident holding `name` that its holder did not find, which blocks its start."""
        holder = self._holder(name)
        return [
            owner
            for owner in self.covering(name)
            if not (holder and holder in finders_of(self._memory.of(owner)[INCIDENT_LABEL]))
        ]

    def _answer_idle(self: TaskActor, name: str, idle: derivation.IdleAnswer) -> bool:
        """Answer the idle holder of `name`: on `idle.wake`, send it its next step and count that at its progress, else
        send nothing. False while the holder is busy (`confirm` raises), when the settle is answered again once it is
        not. The wake of an ended wait restarts the count."""
        with self._lock:  # a memory write replaces the whole record, so one made off the lock can revert another's
            self._memory.keep(name, busy=None)
        if not self._confirmed(name):
            return False  # the ended wait stays kept: it is what the settle answered once idle wakes on
        if not idle.wake:
            return True
        with self._lock:
            self._memory.keep(name, awaited=None, resume_held=None, unreachable=None)
            if idle.wait_ended:
                self._memory.keep(name, resumes=None)
        self._send_nudge(name, "idle_settle", lambda: self._count_nudge(name, idle.key))
        return True

    def _hear_silence(self: TaskActor, name: str) -> None:
        """A working task's silence check fell due. Its session, silent for `silence_s` since it was last heard or the task
        entered the lane, with no wait holding the nudge off (`liveness.held`), no delivery or lens running, no start a
        rule owes and no checks
        inside their bound, is nudged once at the task's progress, on the settle's count. One still silent at that progress
        is parked: `_NUDGE_ANSWER_S` after a nudge it never answered, or a threshold after it while its Review move stands
        refused. The check is armed again one threshold after the session was last heard or nudged, or from now once it is
        silent."""
        with self._lock:
            agent = self._feed.task(name, lean=True)
            if agent is None or agent["state"] != self._feed.roles.working or self._state is None or self._idle is None:
                return
            if not self._ruled(agent["state"], "silent_session"):
                return
            heard = session_activity.entry(self._state, name)
            nudged = self._memory.of(name).get("nudged") or 0.0
            quiet, now = max(heard["at"], derivation.entered(agent), nudged), self._wall()
            silence = self._limits.silence_s
            silent = now - quiet > silence
            self._deadlines.arm(_SILENT + name, (now if silent else quiet) + silence)
            if not silent or agent.get("frozen") or self._awaits(agent, bounded=True) or self._port.start_owed(agent):
                return
            key = self._nudge_key(agent)
            spent = self._memory.resumes(name, key)[1] >= _ONE_TRY
            if spent:
                refused = bool(refusal_of(self._memory.of(name)))
                unanswered = quiet == nudged  # neither heard nor back in the lane since
                # a resume no session has reported yet is its start bound's to answer, and a usage-limit stop its account's
                stop = usage_limits.stop_of(self._state, name)
                waiting = self._memory.has(name, "resumed") or (stop is not None and not stop.get("failed"))
                if not nudged or waiting or not (refused or unanswered):
                    return
                if not refused and now < nudged + _NUDGE_ANSWER_S:
                    self._deadlines.arm(_SILENT + name, nudged + _NUDGE_ANSWER_S)
                    return
            checks = self._feed.machine_task(_CHECKS, name) or {}
            pipeline = checks.get("active") if checks.get("state") == _PENDING else None
            call = heard["since"] if heard["calls"] else None
            late = self._awaits(agent)  # no wait within its bound is left, so this is one past it
        background = self._background_at(name)  # off the lock: it reads the transcript
        if held(Waits(call, background, pipeline), now, silence):
            return
        if spent:
            self._park_silent(name, key, (heard["at"], nudged), _last_wait(late, call, background, self._feed.zone))
        else:
            self._send_nudge(name, "silent_session", lambda: self._count_nudge(name, key))

    def _park_silent(self: TaskActor, name: str, key: tuple[Any, ...], seen: tuple[float, float], waited: str) -> None:
        """Park the task whose holder stayed silent after its one nudge at progress `key`, last waiting on `waited`; `seen`
        is when it was last heard and last nudged."""
        if self._asking(name):
            return
        heard_at, _ = seen
        with self._lock:
            agent = self._feed.task(name, lean=True)
            # read again: the holder may have been heard, nudged, moved on or progressed while its transcript was read
            if (
                agent is None
                or self._state is None
                or agent["state"] != self._feed.roles.working
                or (session_activity.entry(self._state, name)["at"], self._memory.of(name).get("nudged") or 0.0) != seen
                or self._nudge_key(agent) != key
                or derivation.unmet(self._port, agent)
            ):
                return
            self._memory.keep(
                name, stuck=True
            )  # silent past every wait: its turn never ends, so the park waits for none
            failure = derivation.nudge_spent(self._port, agent, open_criteria(agent.get("criteria", ())))
            idle = int((self._wall() - max(heard_at, derivation.entered(agent))) // 60)
            reason = f"{failure.reason}. Idle for {idle} minutes, last waiting on {waited}"
            self._fail_start(
                name, reason, failure.what, failure.case, lifted_by=failure.lifted_by, criteria=failure.criteria
            )

    def turn_end(self: TaskActor, stop: Mapping[str, Any]) -> dict[str, Any]:
        """The answer to a session ending its turn, from its `Stop` hook input: `declared`, else what is `missing` of the
        working tasks it holds. A task is refused once at its progress: the next such stop parks it in Needs attention
        and reads declared. With no rule on `idle_settle` none is refused."""
        session = str(stop.get("session_id") or "")
        background = waiting(dict(stop)) or self._helpers_running(session)
        with self._lock:
            missing = [
                card["id"]
                for card in held_tasks(self._feed, session)
                if card["state"] == self._feed.roles.working
                and self._ruled(card["state"], "idle_settle")
                and self._refuse_stop(card["id"], session, background)
            ]
        if not missing:
            return {"declared": True}
        lacking = "no park, operator ask, delivery or background work of this session"
        return {"declared": False, "missing": "; ".join(f"{name} has {lacking}." for name in missing)}

    def _refuse_stop(self: TaskActor, name: str, session: str, background: bool) -> bool:
        """Whether the stop of `session` is refused for `name`; one refused already at this progress parks the task, and a
        declared one forgets the refusal. A holder with a restart asked, or on an account that ran out, is never refused:
        it has to go idle."""
        agent = self._feed.task(name, lean=True)
        if agent is None:
            return False
        refused = self._memory.of(name).get("stop_refused")
        restarting = self._state is not None and start_requests.restart_asked(self._state, str(agent.get("assignee")))
        if background or restarting or derivation.declared_exit(self._port, agent) or self._ran_out(name, session):
            if refused:
                self._memory.keep(name, stop_refused=None)
            return False
        mark = digest((session, derivation.entered(agent), self._nudge_key(agent)))
        if not refused or refused[0] != mark:
            self._memory.keep(name, stop_refused=[mark, self._wall()])
            return True
        self._memory.keep(name, stuck=True)  # the turn is ending, and no second settle of it is heard
        failure = derivation.refusal_spent(refused[1], self._feed.zone)
        self._fail_start(name, failure.reason, failure.what, lifted_by=failure.lifted_by)
        return False

    def _nudge_key(self: TaskActor, agent: dict[str, Any]) -> tuple[Any, ...]:
        """What a nudge is counted at: the task's progress and which criteria are resolved. A settle at another key follows
        progress, so it is nudged anew. The key names the nudge, so the nudge and the resume (its `lost_session` row)
        each keep their own one try."""
        items = agent.get("criteria", ())
        return ("nudge", tuple(resolved(item) for item in items), self._progress(agent))

    def _count_nudge(self: TaskActor, name: str, key: tuple[Any, ...]) -> None:
        self._memory.count(name, key, _ONE_TRY, nudged=self._wall())

    def _fault_seen(self: TaskActor, name: str, agent: dict[str, Any]) -> str:
        """What the board observed of a task that went idle with no progress, for the ask that names it."""
        if self._own_prs(agent):
            return "its linked pull request has not changed since the nudge, so nothing moved it"
        delivery = self._feed.delivery_phase
        phase = self._feed.machine_task(delivery, name) if delivery else None
        shipped = f"its {delivery} is at {phase['state']}" if phase else f"no {delivery or 'delivery'} ran"
        return f"{shipped} and no pull request has its branch, so nothing shipped"

    def _asking(self: TaskActor, name: str) -> bool:
        """Whether the holder's own park or close is in flight: the task's pending request is an ask, carrying the
        holder's question, or a landed-elsewhere or reasoned close, none yet answered by a move or a comment. A nudge park would
        drop it: Needs attention waits on none."""
        agent = self._feed.task(name, lean=True)
        return agent is not None and getattr(self._request(agent), "kind", "") in ("ask", "close")

    def _request(self: TaskActor, agent: dict[str, Any]) -> LaneRequest | None:
        """The request the task's History holds for the actor to carry out, None when it holds none or cannot be read."""
        if self._requests is None:
            return None
        try:
            return self._requests.pending(agent["id"], agent.get("entered") or 0.0)
        except Exception as error:
            logger.warning("task actor: cannot read the requests of %s: %s", agent["id"], error)
            note_unsettled()
            return None

    def _confirmed(self: TaskActor, name: str) -> bool:
        """Whether a settled holder is idle: it runs no background command (a settle's own list of them may be lost, or
        never sent) and `idle` confirms it."""
        try:
            if self._background_at(name) is not None:  # off the lock: it reads the transcript
                raise ValueError(f"{name} has a background command running")
            self._idle(name, "confirm")
        except Exception as error:
            logger.info("task actor: %s settled but its holder was not confirm: %s", name, error)
            with self._lock:
                self._memory.keep(name, busy=True)
            return False
        with self._lock:
            # a deferred settle (busy, admission, an ended wait) run after the session woke again: its next settle comes
            return not self._woke(name)

    def _holder_wake(self: TaskActor, name: str, verdict: str) -> bool | None:
        """The actor's own `idle`: `confirm` raises while a delivery or lens of the task runs (a background command is
        `_confirmed`'s), `nudge` wakes the holder with its next step and is False when it sends none, `resume` starts its
        session."""
        if verdict == "confirm":
            with self._lock:
                agent = self._feed.task(name, lean=True)
                if agent is not None and self._awaits(agent):
                    raise ValueError(f"{name} has a delivery or lens running")
        elif verdict == "nudge":
            return self._wake_nudge(name)
        else:
            self._start_session_of(name)
        return None

    def _start_session_of(self: TaskActor, name: str) -> None:
        with self._silence_recorded_once(name):
            self._open_session_of(name)

    @contextmanager
    def _silence_recorded_once(self: TaskActor, name: str) -> Generator[None]:
        """Have the launch rules record one failed run for a service that does not answer, however often the start made
        within is tried again. The task's memory keeps the mark for the lane visit, until the start ends or a session
        starts."""
        with self._lock:
            agent = self._feed.task(name, lean=True)
            visit = [agent["state"], derivation.entered(agent)] if agent else []
            recorded = {name} if self._memory.of(name).get("silence_recorded") == visit else set()
        token = SILENCE_RECORDED.set(recorded)
        owed = False
        try:
            yield
        except Exception as error:
            owed = name in recorded and start_requests.transient(str(error))
            raise
        finally:
            SILENCE_RECORDED.reset(token)
            with self._lock:
                self._memory.keep(name, silence_recorded=visit if owed else None)

    def _open_session_of(self: TaskActor, name: str) -> None:
        """Reuse the task's live session, else start one on its profile, which the resumer pins in place of a dead
        holder, leaving the task in its lane."""
        if self._resumer is None:
            raise ValueError("nothing here starts a session")
        with self._lock:
            agent = self._feed.task(name, lean=True)
            words = self._memory.of(name).get("words")
        said = {"words": words} if words else {}
        stop = self._limit_stop(name)
        woken = stop.get("wake", "") if stop else ""  # what a wake of the session being replaced said
        parked = agent is not None and agent["state"] == self._feed.roles.attention
        if parked and not woken and not derivation.held_answer(agent):  # an answered holder has its answer to act on
            # there for the operator's answer, not to work: its start gives it nothing to read
            self._keep_parked_start(name, derivation.entered(agent))
            self._resumer(name, quiet="1", **said)
            self.queued(name, partial(self._tell_question, name))
            return
        if self._send_answer(name, self._resumer):
            return
        holder = self._holder(name)
        # a restart under way reopens the session it stopped, which replaces nobody
        lost = holder and not self._memory.has(name, "restarting") and self._port.alive(name) is not True
        # events handed for a holder are its delivery's word that it can be reopened, watched or not
        handed = None if self._state is None else start_requests.handed_of(self._state, name)
        if lost and not handed and not self._replaceable(holder):
            logger.warning("task actor: %s is given no new session: %s cannot be watched", name, holder)
            return
        refusal = refusal_of(self._memory.of(name))  # an unheld task's resume is told why its Review move was refused
        self._take_back_question(name)
        handed = None if self._state is None else start_requests.handed_of(self._state, name)
        steps = [_refusal_step(refusal)] if refusal else []
        if woken and not any(woken in step for step in steps):  # a refusal's wake says what its step already does
            steps.append(woken)
        self._start_with_handed(name, self._resumer, steps, handed, said)
        if parked and woken:
            self.queued(name, partial(self._tell_question, name))  # the stopped session's question, if still open

    def _keep_parked_start(self: TaskActor, name: str, stay: float) -> None:
        """Keep the sessions `name` had before its first quiet start of this `stay`: any other holder is new to it."""
        if self._log is None or (self._memory.of(name).get("parked_start") or [None])[0] == stay:
            return
        rows = session_tasks.listed(self._log.engine, name)
        had = [self._holder(name), *(each for row in rows for each in (row.session, row.runs))]
        with self._lock:
            self._memory.keep(name, parked_start=[stay, list(filter(None, had))])

    def _start_with_handed(
        self: TaskActor,
        name: str,
        resumer: Callable[..., object],
        steps: list[str],
        handed: Mapping[str, Any] | None,
        said: Mapping[str, str],
    ) -> None:
        """Start the session of `name` with `steps` and the lines `handed` to it, which stay handed until it has them."""
        if self._state is None or handed is None:
            text = " ".join(steps)
            resumer(name, **said, **({"text": text} if text else {}))
            return
        before = prompted.of(self._state, name)
        lines = handed["lines"]
        if self._in_prompt(name, before, lines):
            lines = {}  # the prompt of the session that runs holds them
        text = " ".join([*steps, *lines.values()])
        parts, lanes = handed.get("parts", {}), handed.get("lanes", {})
        sending = {subject: [line, *parts.get(subject, ("", False))] for subject, line in lines.items()}
        if sending:  # kept before the start, whose session may report while it is still being made
            prompted.sent(self._state, name, sending, self._wall(), lanes=lanes)
        try:
            went = resumer(name, **said, **({"text": text} if text else {}))
        except Exception:
            if sending:
                prompted.keep(self._state, name, before)
            raise
        if not sending:
            return
        if went == prompted.SESSION_LINE:  # counted as the running session is given it
            prompted.forwarded(self._state, name, sending)
        elif isinstance(went, str):  # the session whose prompt holds them, counted once it reports a start
            prompted.named(self._state, name, went)
        else:
            prompted.took(self._state, name, self._holder(name) or handed["session"], sending, lanes)

    @contextmanager
    def _under_answer(self: TaskActor, name: str, due: Due | None) -> Generator[None]:
        """Have the start made within submit the answer under the runs of `due`, which the caller raised and ends."""
        if due is not None:
            self._answers_raised[name] = due._replace(ended=lambda _: None, dropped=lambda: None)
        try:
            yield
        finally:
            self._answers_raised.pop(name, None)

    @contextmanager
    def _caused(self: TaskActor, name: str, cause: str) -> Generator[None]:
        """Keep `cause` as why a session started within starts, for its binding; one no binding took goes with it."""
        if self._state is not None:
            session_tasks.waking(self._state, name, cause)
        try:
            yield
        finally:
            if self._state is not None:
                session_tasks.woken(self._state, name, self._limits.attach_s)

    def _wake_released(self: TaskActor, name: str, lane: str | None) -> None:
        """A task out of Waiting into Review or In Progress gets its session; a Ready one is the scheduler's."""
        if self._feed.roles.staffed(lane):
            with self._caused(name, "released"):
                self._start_session_of(name)

    def _wake_nudge(self: TaskActor, name: str) -> bool:
        with self._lock:
            agent = self._feed.task(name, lean=True)
            if agent is None or agent["state"] != self._feed.roles.working:
                return False  # parked meanwhile: no wake
            at = datetime.fromtimestamp(self._wall(), self._feed.zone).strftime("%H:%M:%S")
            # leads the step, as a wake line cuts a long value: a step due again is not the words the session already heard
            text = f"{at} nudge: {self._next_step(name, agent)}"
        if not self._holder(name) or self._port.alive(name) is False:
            raise HolderUnreachable(f"{name} is In Progress with no live session to receive its wake")
        if not self._wake_holder(name, HOLDER_RESUME, text):
            raise ValueError("the log refused the wake")
        return True

    def _next_step(self: TaskActor, name: str, agent: dict[str, Any]) -> str:
        """What a holder is woken with: the recorded Review refusal, else a conflicting pull request and its rebase, else a
        mergeability no event will deliver and its open phase, else its open phase and state, then each open criterion by
        number and text."""
        if refusal := refusal_of(self._memory.of(name)):
            step = _refusal_step(refusal)
        elif conflicting := derivation.conflicting_pulls(self._port, agent):
            step = f"{conflicting[1]} Rebase it on {derivation.rebase_target(self._port, agent)} and push (review-fix)"
        elif dead := self._dead_wait(agent):
            step = f"{dead}; {self._phase_step(name)}"
        else:
            step = self._phase_step(name)
        if opened := open_criteria(agent.get("criteria", ())):
            step += "; open criteria: " + "; ".join(f"#{n} {text[:_CRITERION_CHARS]}" for n, text in opened)
        return step

    def _phase_step(self: TaskActor, name: str) -> str:
        for parent, links in self._links.items():
            if not (phase := self._phase(parent, name)):
                continue
            for link in links:
                if link["state"] == phase["state"]:
                    placed = self._feed.machine_task(link["machine"], name)
                    return f"continue the {link['machine']} phase" + (f" at {placed['state']}" if placed else "")
        return "continue the task's work"

    def _send_nudge(self: TaskActor, name: str, fact: str, count: Callable[[], None]) -> None:
        """Send the holder's nudge for `fact`, once: one that fails is the holder's loss, which `_nudge_failed` answers, since a
        holder whose nudge was lost settles no more and no later settle comes."""
        try:
            if self._idle(name, "nudge") is False:
                return  # none was sent, so none is counted
        except Exception as error:
            logger.info("task actor: %s settled but its holder was not nudged: %s", name, error)
            self._nudge_failed(name, error)
            return
        with self._lock:
            count()
            session_tasks.nudged(self._feed.engine, name, self._wall())
        self._ran_watch(name, self._feed.roles.working, fact)

    def _ruled(self: TaskActor, lane: str, field: str) -> bool:
        """Whether a rule binds `field` in `lane`: no rule, no session step."""
        return watches_field(self._waits.get(lane, {}), field)

    def _ran_watch(self: TaskActor, name: str, lane: str | None, field: str) -> None:
        if self._policy is not None and lane is not None:
            self._policy.ran(name, lane, field, self._wall())

    def _nudge_failed(self: TaskActor, name: str, error: Exception) -> None:
        """A holder no session can reach is resumed once, as the `lost_session` row resumes one, which parks the task only when no
        session can start; any other failure parks it with the reason; a task no longer In Progress needs neither, and
        one whose own park or close is in flight (`_asking`) is left for its answer."""
        if self._asking(name):
            return
        with self._lock:
            agent = self._feed.task(name, lean=True)
            if agent is None or agent["state"] != self._feed.roles.working:
                return
            if not isinstance(error, HolderUnreachable):
                self._fail_start(name, f"its holder's nudge failed: {error}", "could not be nudged")
                return
        self._lose(name, unreachable=True)

    def _fail_start(
        self: TaskActor,
        name: str,
        why: str,
        what: str = "was resumed with no progress",
        case: str = "",
        board_fault: bool = False,
        fault: str = "",
        lifted_by: tuple[Lift, ...] | None = None,
        criteria: str = "",
    ) -> None:
        """Record the start `name` needed and could not have. With `fault` it is kept as a failed run of that kind, which
        a rule moves; else the task is touched and the `failed_start` row of its lane parks it."""
        agent = self._feed.task(name, lean=True)
        visit = None if agent is None else (agent["state"], derivation.entered(agent))
        if lifted_by is None:  # a question of the park's own, else the plain one
            lifted_by = () if case else (LiftName.PULL_REQUEST,)
        self._start_failures[name] = StartFailure(
            why, what, case, criteria, board_fault=board_fault, visit=visit, fault=fault, lifted_by=lifted_by
        )
        self.touch([TaskTouched(name, Trigger.ON_IDLE, "start failed")])
        roles = self._feed.roles
        if fault and agent is not None and agent["state"] in (roles.ready, roles.working, roles.review):
            self._keep_start_fault(agent)

    def _carries_on(self: TaskActor, name: str, why: str) -> bool:
        """Whether the holder of `name` is under restart, or live and at work: a failed start was then a competing one, and
        parks nothing."""
        agent = self._feed.task(name, lean=True)
        at_work = self._marked(name, "at_work") and self._port.alive(name) is True
        if agent is None or not (at_work or self._under_restart(name)):
            return False
        logger.info("task actor: %s is not parked for a failed start, its holder carries on: %s", name, why)
        return True

    def _started_failed(self: TaskActor, name: str, reason: str) -> None:
        """A rule moved `name` for a start that could not be had: take the failure back and keep the paragraph the board
        shows, whose mark the holder at work lifts."""
        self._memory.keep(name, start_ask=reason, lift_owed=None)
        self._start_failures.pop(name, None)
        if self._state is not None:
            start_requests.forgive(self._state, name)

    def touch_failed_starts(self: TaskActor) -> None:
        """The follower's callback for the failed starts: each is a start its task needed, so the task is touched and the
        failure kept as a run a rule reacts to, or for a board fault parked on the next deploy. A failure of a task out of
        the lanes that wait on it, or one whose task another session runs or whose holder carries on, is taken back."""
        if self._state is None:
            return
        unkept = start_requests.unkept(self._state)  # read first: a newer failure then differs from the row seen here
        faults = start_requests.board_faults(self._state)
        failed = start_requests.failed(self._state)
        with self._lock:
            carried = set()
            for name, reason in failed.items():
                if start_requests.held_elsewhere(reason) or self._carries_on(name, reason):
                    carried.add(name)  # the task runs: nothing to park
                else:
                    self._start_failures[name] = StartFailure(
                        reason, "could not be started", board_fault=name in faults, fault=START_FAULT
                    )
            self.touch([TaskTouched(name, Trigger.ON_IDLE, "start failed") for name in failed])
            for name, reason in failed.items():
                agent = self._feed.task(name, lean=True)
                roles = self._feed.roles
                if name not in carried and agent and agent["state"] == roles.attention and self._limit_stop(name):
                    self._tell_unreplaced(name, reason)  # the start asked to replace its stopped session
                if name in carried or agent is None or agent["state"] not in (roles.ready, roles.working, roles.review):
                    self._start_failures.pop(name, None)
                    start_requests.forgive(self._state, name)
                elif name in unkept and self._keep_start_fault(agent):
                    start_requests.mark_kept(self._state, name, unkept[name])

    def _keep_start_fault(self: TaskActor, agent: dict[str, Any]) -> bool:
        """Keep the start failure of `agent` as a failed run of its kind, unless a deploy that fixes the board's own
        fault is what it waits on. False when the store refused the run."""
        name = agent["id"]
        failure = self._start_failures.get(name)
        if failure is None or (failure.board_fault and self._port.deploy_event()):
            return True
        return self._keep_failure(name, failure.fault, derivation.start_fault_reason(self._port, agent, failure))

    def _comments(self: TaskActor, agent: dict[str, Any]) -> list[str] | None:
        """The texts of the task's comments, oldest first, None when the read fails."""
        try:
            return self._texts(agent)
        except Exception as error:
            logger.warning("task actor: cannot read the comments of %s: %s", agent["id"], error)
            return None

    def _texts(self: TaskActor, agent: dict[str, Any]) -> list[str]:
        comments = (self._read(agent["id"]) or {}).get("comments") or []
        return [str(comment.get("text") or "") for comment in comments]

    def _tell(self: TaskActor, name: str, cause: str, reason: str, event: str, **data: str) -> bool:
        """Publish `event` for the holder of `name` as the rules for `cause` say, with none nothing. False when the log
        refused it."""
        if not (due := self._raise_due(name, cause, reason)):
            return True
        agent = self._feed.task(name, lean=True)
        # a line an ended session is handed restarts it while its task is worked, which `send_message` never does
        if not due.wakes and agent and self._feed.roles.staffed(agent["state"]) and self._port.alive(name) is False:
            due.ended("its session has ended, which only a `wake` rule restarts")
            return True
        if due.words and not self._wake_holder(name, event, due.words, **data):
            due.dropped()
            return False
        due.ended(None)
        return True

    def _wake_holder(self: TaskActor, name: str, event: str, reason: str, **data: str) -> bool:
        """Publish `event` on the task's topic, which the holder's consumer carries (`task.<id>.review_refused`); False
        when the log refused it. A holder stopped on its usage limit is sent nothing: `reason` is kept on its stop, for
        the session that replaces it."""
        # with no way to start a session it is sent as ever
        if self._idle is not None and (state := self._state) is not None and (stop := self._limit_stop(name)):
            owed = stop.get("wake", "")
            words = owed if reason in owed else f"{owed} {reason}".strip()
            usage_limits.amend(state, name, stop["at"], wake=words, failed=None)
            self._queue(name, partial(self._send_limit, name))
            return True
        # a board whose working state links no phase machine still wakes its holder, on the board's own
        working = phase_machine(self._feed.machines, BOARD, self._feed.roles.working) or BOARD
        if self._log is None:
            return True
        return (
            machine_events.publish(
                working, event, actor=ACTOR, task=name, data={"reason": reason, **data}, log=self._log
            )
            is not None
        )
