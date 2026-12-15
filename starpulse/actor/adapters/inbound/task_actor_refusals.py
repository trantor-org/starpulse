"""The holds a refused move leaves: from Done, from Review, and a release awaiting repair."""

from typing import TYPE_CHECKING

from starpulse.actor.adapters.inbound.task_actor_shared import _lint_record, logger
from starpulse.actor.model.derivation import DONE_HELD
from starpulse.event_log import start_requests

if TYPE_CHECKING:  # annotation only
    from starpulse.actor.adapters.inbound.task_actor import TaskActor

#: What the task actor comments when the board refuses a task's release to Ready, before the refusal.
LINT_REFUSED = "Release to Ready refused, repair the record to release it:"


class RefusalsMixin:
    def _hold_done(self: TaskActor, name: str, refusal: str) -> None:
        """Record a refused Done move on the task and wake its holder with the refusal, once per refusal: the move is
        tried again when the task or its pull request changes, so without the note and the wake a merged task sits in
        its lane, and without the memo of the note each retry would wake the holder with the same line again."""
        reason = refusal.rstrip(".")
        note = f"{DONE_HELD} {reason}."
        if note in self._comment_texts(name):
            return
        written = self._apply(name, {}, note)
        if not written.ok:
            logger.warning("task actor: the Done refusal of %s was not commented: %s", name, written.output)
        self._wake_holder(name, "DONE_REFUSED", reason)

    def _hold_review(self: TaskActor, name: str, refusal: str) -> None:
        """Comment the refusal of a working task's move to Review on the task and wake its holder with it, once per
        refusal and pull request head: the move is tried again when the task's record or its pull request changes, so
        without the note and the wake a pull request with green checks sits In Progress with the reason only in the
        service log. The note names the head, so a restart, a lane round trip or a refusal that returns does not
        repeat what the task's comments already hold."""
        agent = self._feed.task(name, lean=True)
        reason = refusal.rstrip(".")
        heads = ", ".join(sorted(head[:12] for head in self._heads(agent).values()))
        note = (
            f"Review refused: {reason}. The task actor tries the move again when the task or its pull request changes; "
            f"do not retry it{f' (head {heads})' if heads else ''}"
        )
        self._lint_held[name] = _lint_record(agent)  # an edit that repairs it is a change
        self._refused[name] = note
        if note in self._comment_texts(name):
            return
        # the head goes in the wake too: without it a new head's line repeats the last one byte for byte
        if not self._wake_holder(name, "REVIEW_REFUSED", reason, **({"head": heads} if heads else {})):
            return  # the wake and the note are both tried again on the next change
        written = self._apply(name, {}, note)
        if not written.ok:
            logger.warning("task actor: the Review refusal of %s was not commented: %s", name, written.output)

    def _comment_texts(self: TaskActor, name: str) -> set[str]:
        try:
            comments = (self._read(name) or {}).get("comments") or []
        except Exception as error:  # an unread board comments again, which a repeat costs less than a lost refusal
            logger.warning("task actor: cannot read the comments of %s: %s", name, error)
            return set()
        return {str(comment.get("text") or "").strip() for comment in comments}

    def _release(self: TaskActor, name: str) -> None:
        # The hook's return does not prove a session started (it may stop waiting on a start that later fails), and a
        # hook killed at its timeout does not prove none did (its start goes on without it), so the release stays owed
        # until one is heard, and the `session_lost` row resumes it once the start bound has passed. Parking on a timeout
        # would leave that session running on a Waiting task.
        admitted = name in self._admitted
        self._admitted.discard(name)  # the board counts the slot from here
        if not self._session_live(name) and not admitted and not self._room(name, "resume"):
            logger.info("task actor: %s is released and its session waits for room", name)
            return  # the `session_lost` row starts it, as the release is still owed
        try:
            self._released(name, self._feed.roles.working)
        except Exception as error:
            if not start_requests.transient(str(error)):
                with self._lock:  # a notifier thread, and a memory write replaces the task's whole record
                    self._memory.keep(name, release_due=None)
                raise
            logger.warning("task actor: the release of %s is unanswered, not failed: %s", name, error)
        with self._lock:
            owed = self._memory.has(name, "release_due")  # no SESSION_STARTED yet
        if owed:
            self._retry_later(name, lambda: self._release_unheard(name))

    def _release_unheard(self: TaskActor, name: str) -> None:
        with self._lock:
            if name in self._awake:  # a session at work answers the release, though it took no new prompt
                self._memory.keep(name, release_due=None)
                return
        self._lose(name)

    def _attend_unstarted(self: TaskActor, name: str, visit: object) -> None:
        with self._lock:
            agent = self._feed.task(name, lean=True)
            if (
                agent is None
                or agent["state"] != self._feed.roles.working
                or self._released_visit.get(name) is not visit
            ):
                return
            self._fail_start(
                name,
                "no session could be started for it",
                "left Waiting but no session started",
                "Start a session on it?",
                ("start it by hand", "rescope the task"),
                unstarted=True,
            )

    def _hold_for_repair(self: TaskActor, name: str, refusal: str) -> None:
        """Leave a task whose release the board refused in its lane and comment the refusal once, no operator
        question: any editor of the record repairs it, and the actor tries the release again when the record changes."""
        self._lint_held[name] = _lint_record(self._feed.task(name, lean=True))
        self._memory.keep(name, lint_held=True)
        note = f"{LINT_REFUSED} {refusal.rstrip('.')}."
        if note in self._comment_texts(name):
            return
        written = self._apply(name, {}, note)
        if not written.ok:
            logger.warning("task actor: the release refusal of %s was not commented: %s", name, written.output)
