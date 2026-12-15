"""The one lane write, what follows a landed move, and what a refused or locked one does."""

import sys
from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from starpulse.actor.adapters.inbound import task_actor_shared as shared
from starpulse.actor.adapters.inbound.task_actor_shared import ACTOR, BOARD, _unpinned_why, logger
from starpulse.actor.model.derivation import FAULT, FAULT_NEXT
from starpulse.board.model import criteria
from starpulse.board.model.acceptance import open_criteria
from starpulse.board.model.seam import COMMENT_CAP, HELD, TaskEditor, Written, moved_by
from starpulse.event_log import events as machine_events
from starpulse.event_log import incident_requests
from starpulse.event_log.incident_scope import token
from starpulse.event_log.stream import Unavailable
from starpulse.machine_engine.model.runner import field_matches
from starpulse.pulls.model import actor_faults

if TYPE_CHECKING:  # annotation only
    from starpulse.actor.adapters.inbound.task_actor import TaskActor

MILESTONE = "milestone"
#: The incident type of a refused exit from Needs attention, keyed by the task.
EXIT_INCIDENT = "lane_exit"
#: How many of a hold's reasons its comment lists; the rest are counted.
HOLD_REASONS_LISTED = 3


def _hold_comment(prefix: str, reasons: Sequence[str]) -> str:
    """The comment for a hold: the first few `reasons` and a count of the rest, clipped to the comment cap."""
    text = f"{prefix} {'; '.join(reasons[:HOLD_REASONS_LISTED])}"
    if len(reasons) > HOLD_REASONS_LISTED:
        text += f" (and {len(reasons) - HOLD_REASONS_LISTED} more)"
    return f"{text}."[:COMMENT_CAP]


class WriteMixin:
    def _init_write(
        self, edit: TaskEditor, judge: TaskEditor, guards: Mapping[tuple[str, str], Mapping[str, Any]]
    ) -> None:
        #: The Board machine's guard of each edge `(lane, event)` that declares one, as `{"if": when, "unless": when}`.
        self._guards = guards
        self._edit = edit
        self._judge = judge
        #: The webhook receipt each task's move was last timed from: a task reopened onto the same merge is not timed again.
        self._receipt_timed: dict[str, float] = {}

    def _write(
        self: TaskActor,
        name: str,
        target: str,
        comment: str,
        observed: float,
        source: str,
        stale: Mapping[str, Any] = {},
        merged: float | None = None,
        timed: bool = False,
        received: float | None = None,
        start: bool = False,
        event: str = "",
        answer: str = "",
        session: str = "",
        dispatch: tuple[str, bool, float] | None = None,
        parked: str = "",
        wake: bool = True,
        again: Callable[[], None] | None = None,
        raise_locked: bool = False,
    ) -> bool:
        if self._barred(name, source, target, event, session or (dispatch[0] if dispatch else "")):
            return False
        changes = {"status": target, **stale}
        judged_on = self._judged_on(name) if target == self._review else ""  # read before another writer can save
        refusal = self._judged(name, changes, comment)
        held = name in self._refused_moves  # a move the board refused waited on its repair, not on the merge webhook
        begun = self._clock()
        with moved_by(event):  # two events may share an edge, so the History records the one that moved it
            written = (
                refusal
                if not refusal.ok
                else self._apply(name, changes, comment, refusal.version, again=again, session=session)
            )
        if merged is not None and refusal.ok:
            self.metrics.merge_board_write.observe(self._clock() - begun)
        if written.ok:
            self._refused_moves.discard(name)
            if target == self._review:
                self._refused.pop(name, None)  # the refusal is repaired: a send-back must not resume on it
                logger.info("task actor: %s moved to %s on %s", name, target, judged_on or "no pull request")
            self._landed(self._clock() - observed)
            if (
                merged is not None and timed
            ):  # timed at the lane write, ahead of the hooks that tell the board and holder
                self.metrics.merge_move.observe(max(0.0, self._wall() - merged))
                if received is not None and not held and self._receipt_timed.get(name) != received:
                    self._receipt_timed[name] = received
                    self.metrics.receipt_done.observe(max(0.0, self._wall() - received))
            roles = self._feed.roles
            if source == roles.waiting and (heard_at := self._heard_at.pop(name, None)) is not None:
                lag = max(0.0, self._wall() - heard_at)
                self.metrics.park_release.observe(lag)
                logger.info("task actor: %s released to %s %.1f s after its event", name, target, lag)
            visit = object()  # told apart from a later release of the task by its failure hook
            if source == roles.waiting and target == roles.working:
                self._released_visit[name] = visit
            if source == roles.waiting and target in (roles.ready, roles.review, roles.working):
                if target == roles.working and self._log is not None:  # held busy until the hook runs, or a restart's
                    self._memory.keep(name, release_due=True)  # until answered; `_resume_dropped` reads it
                self._notice(  # the hook is handed the lane it was released to, so it need not read a loaded board
                    self._release if target == roles.working else lambda task: self._released(task, target),
                    name,
                    "was released but its holder was not told",
                    on_failure=(lambda: self._attend_unstarted(name, visit)) if target == roles.working else None,
                )
            if dispatch is not None:  # a session was dispatched to the task: it holds it, and its answer wakes it
                self._session_sent[name, "session_pinned"] = (dispatch[0], "hold", dispatch[2])
                self._hold(name, dispatch[0])
                self._queue(name, lambda: self._park_claimed(name))
                if dispatch[1]:
                    self._wake_answered(name)
            elif start and self._launch is not None:  # the operator moved an unheld task in
                self._queue(name, lambda: self._send_launch(name))
            elif answer:
                self._queue(name, lambda: self._follow_answer(name, answer))
            elif (
                wake and target == roles.working and source != roles.waiting
            ):  # a Waiting holder hibernated: it needs a start
                self._notice(
                    self._returned,
                    name,
                    "was sent back but its holder was not told",
                    on_failure=lambda: self._lose(name, unreachable=True),
                )
            if target == roles.done:
                self._close_milestone(name)
            return True
        logger.warning("task actor: %s was not moved to %s: %s", name, target, written.output)
        if dispatch is not None:
            self._unpinned[name] = _unpinned_why(written)
        moved = False
        if raise_locked and written.transient:  # the moment stays unacked, and its retry judges the move again
            raise shared.Raced(written.output)
        if written.transient:  # not a refusal: the task stays in its lane and the next pass tries the move again
            self._unsettled = True
            self._tried.pop(name, None)
            exited = self._memory.of(name).get("exited") or {}  # a Board exit goes again on the next pass
            exited.pop(BOARD, None)
            self._memory.keep(name, exited=exited or None)
            return False
        self._refused_moves.add(name)
        if parked:  # a start failure the board refuses to park: the failure is published, the task keeps its lane
            self._unmoved(name, f"{parked}: not parked: {written.output}")
            self._refused_by(written)
            return False
        if target == self._feed.roles.ready:
            self._hold_for_repair(name, written.output)
        elif target == self._feed.roles.done:
            self._hold_done(name, written.output)
        elif target == self._review and source in (self._feed.roles.working, self._feed.roles.attention):
            self._hold_review(name, written.output)
        elif target == self._review and source == self._feed.roles.ready and written.lint:
            moved = self._park_merged(name, source, target, written.output)
        elif not written.lint and target != self._moves.get((source, self._fault_event(source))):
            faulted = self._feed.task(name, lean=True)
            moved = faulted is not None and self._fault(faulted, f"move {source} to {target}", written.output)
        self._refused_by(written)
        return moved

    def _barred(self: TaskActor, name: str, source: str, target: str, event: str, session: str) -> bool:
        """Whether the Board machine's guard on the edge from Needs attention refuses the move: its `ask_unanswered` fact
        holds while the parked question's `operator_answer` criterion is unmet. A refused exit is a bug of its caller, so it is
        logged as an error naming the caller and raised as an incident, and the task keeps its lane."""
        if source != self._feed.roles.attention or target == source:
            return False
        edge = (event or self._event_into(source, target, "") or "").partition(":")[0]
        guard = self._guards.get((source, edge))
        if not guard:
            return False
        agent = self._feed.task(name, lean=True)
        facts = {"ask_unanswered": agent is not None and criteria.unanswered(agent.get("start_criteria") or [])}
        # only this fact's `unless` clause is judged here: an `if` on `reviewable` is the board rules' own
        barred = {key: match for key, match in (guard["unless"] or {}).items() if key in facts}
        if not barred or not field_matches(barred, facts):
            return False
        frame = sys._getframe(2)  # the caller of `_write`
        caller = f"{frame.f_code.co_filename.rpartition('/')[2]}:{frame.f_lineno} {frame.f_code.co_name}"
        logger.error(
            "task actor: %s was refused its %s exit to %s, its parked question is unanswered (writer %s, session %s, caller %s)",
            name,
            edge,
            target,
            ACTOR,
            session or "none",
            caller,
        )
        self._refused_moves.add(name)
        if self._state is not None:
            key = token(name)
            incident_requests.request(
                self._state,
                f"incident.{EXIT_INCIDENT}.{key}",
                {
                    "type": EXIT_INCIDENT,
                    "key": key,
                    "owner": "",
                    "finder": ACTOR,
                    "failingPull": True,
                    "kinds": ["execute"],
                },
            )
        return True

    def _park_merged(self: TaskActor, name: str, source: str, target: str, refusal: str) -> bool:
        """Move a Ready task whose pull request merged to Needs attention when the board refuses its Review move, naming
        the open criteria: no session holds it to wake, and the scheduler skips a merged Ready task, so it would sit."""
        agent = self._feed.task(name, lean=True)
        if agent is None:
            return False
        opened = "; ".join(f"#{number} {text}" for number, text in open_criteria(agent.get("criteria", ())))
        return self._write_fault(
            agent, f"move {source} to {target}: {refusal}" + (f" (open: {opened})" if opened else "")
        )

    def _close_milestone(self: TaskActor, name: str) -> None:
        """Publish `MILESTONE_CLOSED` when the move of `name` to Done left its milestone
        no open task, which the feed lists as any outside Done and Archived: a retro still open keeps the milestone open."""
        roles = self._feed.roles
        agent = self._feed.task(name, lean=True)
        if agent is None or not (milestone := str(agent.get("milestone") or "")):
            return
        wanted = milestone.casefold()
        for other in self._feed.open_tasks(("milestone",)):
            if other["id"] != name and other["milestone"].casefold() == wanted and other["state"] != roles.done:
                return
        if self._log is not None:
            machine_events.publish(MILESTONE, "MILESTONE_CLOSED", actor=ACTOR, run=milestone, log=self._log)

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
        if isinstance(error, Unavailable) and self._halted is not None and self._halted.is_set():
            logger.warning("task actor: %s at %s is left for the next start: %s", name, step, error)
            return False
        fault = f"{step}: {error}"
        if self._faults.get(name) == (lane, fault):
            return False
        self._faults[name] = (lane, fault)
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
        """Publish the failure of `name` on the `task-actor` machine when no move to Needs attention carries it: the
        Recent feed draws it (`ACTOR_FAULT_UNMOVED`), and the task keeps its lane."""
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
            self._faults.pop(name, None)
        return target != lane

    def _apply(
        self: TaskActor,
        name: str,
        changes: Mapping[str, Any],
        comment: str,
        over: str = "",
        again: Callable[[], None] | None = None,
        session: str = "",
    ) -> Written:
        # the lane is recorded under the actor, in the History append of its move; no other task's write holds this one up
        return self._feed.record_write(
            name, (ACTOR, session, ""), lambda: self._edit_retrying(name, changes, comment, over, again)
        )

    def _judged(self: TaskActor, name: str, changes: Mapping[str, Any], comment: str) -> Written:
        try:
            return self._judge(name, changes, comment)
        except Exception as error:  # a board that raises refuses like one that answers no
            return Written(False, str(error))

    def _edit_retrying(
        self: TaskActor,
        name: str,
        changes: Mapping[str, Any],
        comment: str,
        over: str = "",
        again: Callable[[], None] | None = None,
    ) -> Written:
        """The board's edit; while SQLite reports the database locked, its next try waits off the actor lock (a timer
        runs `again`, the operation that failed, or derives the task again when lane facts rebuild it, after each of
        `LOCK_BACKOFF_S`), and a lock that outlasts them is `transient`, a failure of
        the database and no refusal of the change."""
        try:
            written = self._edit(name, changes, comment, actor=ACTOR, over=over)
        except Exception as error:  # a board that raises refuses like one that answers no
            written = Written(False, str(error))
        # a lock arrives raised, or as the refusal of the History append that met it
        if written.ok or "database is locked" not in written.output:
            self._lock_tries.pop(name, None)
            return written
        tries = self._lock_tries.get(name, 0)
        self._lock_tries[name] = tries + 1
        if tries < len(shared.LOCK_BACKOFF_S):
            self._retry_after(shared.LOCK_BACKOFF_S[tries], again or self._derive_overdue, *(() if again else (name,)))
        else:
            self._lock_tries.pop(name, None)
        return written._replace(transient=True)

    def _note_hold(self: TaskActor, agent: dict[str, Any], reasons: tuple[str, ...], prefix: str = HELD) -> None:
        """Comment the hold's reasons on the task under `prefix`, once until they change: a lane change or a restart
        clears `_tried`, so a comment that is already the task's newest is not written again."""
        name, sent = agent["id"], (agent["state"], "hold", reasons)
        if self._tried.get(name) == sent:
            return
        self._tried[name] = sent
        logger.info("task actor: %s is held: %s", name, "; ".join(reasons))
        comment = _hold_comment(prefix, reasons)
        if (texts := self._comments(agent)) and texts[-1].strip() == comment:
            return
        try:
            written = self._edit(name, {}, comment, actor=ACTOR)
        except Exception as error:
            written = Written(False, str(error))
        if not written.ok:
            logger.warning("task actor: the hold of %s was not written: %s", name, written.output)
            self._refused_by(written)
