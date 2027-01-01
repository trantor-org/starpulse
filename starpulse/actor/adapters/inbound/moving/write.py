"""The one lane write: judge, apply, then the effects the row declares; a refused or locked move is told or retried."""

import sys
from collections.abc import Callable, Collection, Mapping, Sequence
from contextlib import nullcontext
from typing import TYPE_CHECKING, Any

from starpulse.actor.adapters.inbound import shared
from starpulse.actor.adapters.inbound.shared import (
    ACTOR,
    BOARD,
    _unpinned_why,
    forgetting,
    logger,
    note_unsettled,
)
from starpulse.actor.model.effects import refusal_is_told
from starpulse.board.model import start_criteria
from starpulse.board.model.acceptance import open_criteria
from starpulse.board.model.writes import AGENT, COMMENT_CAP, HELD, Raced, Written, locked, moved_by
from starpulse.event_log.log import lane_events
from starpulse.event_log.store.actor_history import ACTOR_FAULT
from starpulse.machine_engine.model.runner import bars

if TYPE_CHECKING:  # annotation only
    from starpulse.actor.adapters.inbound.task_actor import TaskActor

#: How many of a hold's reasons its comment lists; the rest are counted.
HOLD_REASONS_LISTED = 3
#: Seconds until a move is judged again when its task was saved between the judgement and the write.
_RACED_RETRY_S = 1.0


def _hold_comment(prefix: str, reasons: Sequence[str]) -> str:
    """The comment for a hold: the first few `reasons` and a count of the rest, clipped to the comment cap."""
    text = f"{prefix} {'; '.join(reasons[:HOLD_REASONS_LISTED])}"
    if len(reasons) > HOLD_REASONS_LISTED:
        text += f" (and {len(reasons) - HOLD_REASONS_LISTED} more)"
    return f"{text}."[:COMMENT_CAP]


class WriteMixin:
    def _init_write(
        self,
        edit: Callable[..., Written],
        judge: Callable[..., Written],
        guards: Mapping[tuple[str, str], Mapping[str, Any]],
    ) -> None:
        #: The Board machine's guard of each edge `(lane, event)` that declares one, as `{"if": when, "unless": when}`.
        self._guards = guards
        self._edit = forgetting(edit)  # a pass reads again the records its write changed
        self._judge = judge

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
        effects: Collection[str] = (),
        start: bool = False,
        event: str = "",
        answer: str = "",
        session: str = "",
        dispatch: tuple[str, bool, float] | None = None,
        parked: str = "",
        again: Callable[[], None] | None = None,
        raise_locked: bool = False,
        lifts_ask: bool = False,
        ask_fields: Mapping[str, Any] = {},
        answer_refused: Callable[[str], None] | None = None,
    ) -> bool:
        """Judge the move of `name` from `source` to `target`, apply it, then carry out the row's `effects` in order
        (`_carry_out`). A move the board refuses is a fault (`_refuse`).
        With `answer_refused` the move is a session's request: the rules, which never refuse the task actor, judge it as
        that session's first, and their refusal is answered rather than made."""
        # `lifts_ask`: the move lifts the ask of a failed start, which the task's holder at work made moot
        if not lifts_ask and self._barred(name, source, target, event, session or (dispatch[0] if dispatch else "")):
            return False
        changes = {"status": target, **stale, **ask_fields}
        judged_on = self._judged_on(name)  # read before another writer can save
        writer = {} if answer_refused is None else {"actor": AGENT}
        refusal = self._judged(name, changes, comment, again, **writer)
        if answer_refused is not None and not refusal.ok:
            if locked(refusal.output):
                note_unsettled()
                self._untry(name)
            else:
                answer_refused(f"Close request refused: {refusal.output}")
            return False
        held = self._memory.has(
            name, "move_refused"
        )  # a move the board refused waited on its repair, not on the merge webhook
        begun = self._clock()
        # an answer's wake is the one line its holder is sent; one it cites (`session`) or a start tells hears the move
        told_by_wake = bool(answer) and self._holder(name) != session and self._wakes_answered(name)
        passed_over = self._pass_over_release(name, source, target)
        lane_mark = lane_events.quieted() if told_by_wake or passed_over else nullcontext()
        with moved_by(event), lane_mark:  # two events may share an edge, so the History records the one that moved it
            written = (
                refusal
                if not refusal.ok
                else self._apply(name, changes, comment, refusal.version, again=again, session=session)
            )
        if merged is not None and refusal.ok:
            self.metrics.merge_board_write.observe(self._clock() - begun)
        if written.ok:
            heard_at = self._memory.of(name).get("heard_at")
            self._memory.keep(
                name, move_refused=None, refused=None, hold=None, heard_at=None
            )  # the refusal is repaired: a send-back must not resume on it
            logger.info("task actor: %s moved to %s on %s", name, target, judged_on or "no pull request")
            self._landed(self._clock() - observed)
            if (
                merged is not None and timed
            ):  # timed at the lane write, ahead of the hooks that tell the board and holder
                self.metrics.merge_move.observe(max(0.0, self._wall() - merged))
                if received is not None and not held and self._memory.of(name).get("receipt_timed") != received:
                    self._memory.keep(name, receipt_timed=received)
                    self.metrics.receipt_done.observe(max(0.0, self._wall() - received))
            self._carry_out(
                effects,
                name,
                target,
                heard_at=heard_at,
                start=start,
                answer=answer,
                dispatch=dispatch,
            )
            return True
        logger.warning("task actor: %s was not moved to %s: %s", name, target, written.output)
        if dispatch is not None:
            self._memory.keep(name, unpinned=_unpinned_why(written))
        if raise_locked and written.transient:  # the moment stays unacked, and its retry judges the move again
            raise Raced(written.output)
        if written.transient:  # not a refusal: the task stays in its lane and the move is tried again
            note_unsettled()
            self._untry(name)
            if not locked(written.output):  # raced, and maybe by a save no pass hears of; a lock is already owed
                self._owe(name, "derive", lambda: self._derive_overdue(name), after=_RACED_RETRY_S)
            exited = self._memory.of(name).get("exited") or {}  # a Board exit goes again on the next pass
            exited.pop(BOARD, None)
            self._memory.keep(name, exited=exited or None)
            return False
        self._memory.keep(name, move_refused=True)
        if parked:  # a start failure the board refuses to park: the failure is published, the task keeps its lane
            self._keep_failure(name, ACTOR_FAULT, f"{parked}: not parked: {written.output}")
            self._refused_by(written)
            return False
        self._refuse(name, source, target, written)
        self._refused_by(written)
        return False

    def _refuse(self: TaskActor, name: str, source: str, target: str, written: Written) -> None:
        """A move the board refuses is a bug, as the rules for it are read first: it is kept as a fault, and no other
        lane is tried. A rule's refusal to move work in progress to Review is no bug where a live holder is told it
        (`_tell_refusal`), whichever writer met it. The fault's own move is left: a refusal there has nowhere further
        to go."""
        if target == self._moves.get((source, self._fault_event(source))):
            return
        if (
            written.lint
            and refusal_is_told(self._feed.roles, source, target)
            and self._tell_refusal(name, written.output)
        ):
            return
        if (agent := self._feed.task(name, lean=True)) is not None:
            self._fault_refused(agent, target, written)

    def _fault_refused(self: TaskActor, agent: dict[str, Any], target: str | None, written: Written) -> None:
        opened = "; ".join(f"#{number} {text}" for number, text in open_criteria(agent.get("criteria", ())))
        named = (
            f" (open: {opened})" if opened and written.lint else ""
        )  # no session reads the refusal: name what is left
        self._fault(agent, f"move {agent['state']} to {target}", f"{written.output}{named}")

    def _bars(self: TaskActor, name: str, source: str, target: str, event: str) -> bool:
        """Whether a guard of the Board machine on the edge refuses the move: its `ask_unanswered` fact holds while the
        parked question's `operator_answer` criterion is unmet."""
        if target == source:
            return False
        edge = (event or self._event_into(source, target, "") or "").partition(":")[0]
        guard = self._guards.get((source, edge))
        if not guard:
            return False
        agent = self._feed.task(name, lean=True)
        facts = {"ask_unanswered": agent is not None and start_criteria.unanswered(agent.get("start_criteria") or [])}
        # only this fact's `unless` clause is judged here: an `if` on `reviewable` is the board rules' own
        return bars(guard["unless"], facts)

    def _barred(self: TaskActor, name: str, source: str, target: str, event: str, session: str) -> bool:
        """Whether the guard refuses the move (`_bars`). A refused exit is a bug of its caller, so it is logged as an
        error naming the caller, and the task keeps its lane."""
        if not self._bars(name, source, target, event):
            return False
        edge = (event or self._event_into(source, target, "") or "").partition(":")[0]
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
        self._memory.keep(name, move_refused=True)
        return True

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
            name, (ACTOR, session, ""), lambda: self._edit_or_owe(name, changes, comment, over, again)
        )

    def _judged(
        self: TaskActor,
        name: str,
        changes: Mapping[str, Any],
        comment: str,
        again: Callable[[], None] | None,
        **writer: str,
    ) -> Written:
        try:
            judged = self._judge(name, changes, comment, **writer)
        except Exception as error:  # a board that raises refuses like one that answers no
            judged = Written(False, str(error))
        return self._owe_locked(name, judged, again)

    def _edit_or_owe(
        self: TaskActor,
        name: str,
        changes: Mapping[str, Any],
        comment: str,
        over: str = "",
        again: Callable[[], None] | None = None,
    ) -> Written:
        """The board's edit, a locked database's refusal of it owed again (`_owe_locked`)."""
        try:
            written = self._edit(name, changes, comment, actor=ACTOR, over=over)
        except Exception as error:  # a board that raises refuses like one that answers no
            written = Written(False, str(error))
        return self._owe_locked(name, written, again)

    def _owe_locked(self: TaskActor, name: str, written: Written, again: Callable[[], None] | None) -> Written:
        """A judgement or edit the database refused as locked is `transient`, a failure of the database and no refusal
        of the change, and `Deadlines` runs `again` (the operation that failed) or derives the task again, when lane
        facts rebuild it, once its retry delay passes."""
        # a lock arrives raised, or as the refusal of the History append that met it
        if written.ok or not locked(written.output):
            return written
        if again is None:
            self._owe(name, "derive", lambda: self._derive_overdue(name))
        else:
            self._owe(name, getattr(again, "__qualname__", ""), again)
        return written._replace(transient=True)

    def _note_hold(self: TaskActor, agent: dict[str, Any], reasons: tuple[str, ...], prefix: str = HELD) -> None:
        """Save the hold's reasons on the task under `prefix`, as a refused move's is saved, marked `hold`: the first pass
        that finds no hold drops them (`_derive`). Comment them too, once until they change: a lane change or a restart
        clears `tries`, so a comment that is already the task's newest is not written again."""
        # a try per prefix: two holds of one pass would otherwise replace each other's, and each comment again
        name, sent = agent["id"], (agent["state"], f"hold {prefix}", reasons)
        comment = _hold_comment(prefix, reasons)
        if (this := shared.PASS.get()) is not None:
            this.held = True
        self._memory.keep(name, refused=comment, hold=True)
        if self._was_tried(name, sent):
            return
        self._try(name, sent)
        logger.info("task actor: %s is held: %s", name, "; ".join(reasons))
        if (texts := self._comments(agent)) and texts[-1].strip() == comment:
            return
        try:
            written = self._edit(name, {}, comment, actor=ACTOR)
        except Exception as error:
            written = Written(False, str(error))
        if not written.ok:
            logger.warning("task actor: the hold of %s was not written: %s", name, written.output)
            self._refused_by(written)
