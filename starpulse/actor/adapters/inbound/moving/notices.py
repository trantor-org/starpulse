"""Board hooks of written moves, run in order on notifier threads."""

import time
from collections.abc import Callable
from typing import TYPE_CHECKING

from starpulse.actor.adapters.inbound.shared import logger, note_hooked
from starpulse.board.model.writes import Raced, locked

if TYPE_CHECKING:  # annotation only
    from starpulse.actor.adapters.inbound.task_actor import TaskActor

_NOTICE_JOIN_S = 10.0


class NoticesMixin:
    def _notice(
        self: TaskActor,
        hook: Callable[[str], object],
        name: str,
        missed: str,
        on_failure: Callable[[Exception], None] | None = None,
    ) -> None:
        """Queue the in-process wake of a task the actor just moved, to run after the move releases the actor's lock; a
        failure is logged, then `on_failure` is given it."""
        note_hooked()

        def run() -> None:
            try:
                hook(name)
            except Exception as error:  # the move stands; a wake is not part of the write
                logger.exception("task actor: %s %s", name, missed)
                if on_failure is not None:
                    on_failure(error)

        self._queue(name, run)

    def queued(self: TaskActor, name: str, run: Callable[[], None]) -> None:
        """`_queue` for a caller off the actor, which sees no failure to retry: a `run` the locked database refused runs
        again once `Deadlines`' retry delay passes."""

        def retrying() -> None:
            try:
                run()
            except Exception as error:
                if not (isinstance(error, Raced) or locked(str(error))):
                    raise
                self._owe(name, f"queued:{id(run)}", retrying)

        self._queue(name, retrying)

    def _queue(self: TaskActor, name: str, run: Callable[[], None]) -> None:
        """Run `run` on a notifier thread, after the actor's lock is released: after the task's notices queued before
        it, and alongside other tasks' notices, so a batch of releases does not wait one hook timeout per task."""
        self._hooks.queue(name, run)

    def _turn_away(self: TaskActor, name: str, session: str, taken: bool) -> None:
        """Queue the turning away of `session`, which `name` keeps under `turning_away` until it is done, so one a server
        stop cut off, or whose session did not stop, is queued again at the next start."""

        def run() -> None:
            if self._policy is None or not self._policy.turn_away(name, session, taken=taken):
                return
            with self._lock:
                pending = self._memory.of(name).get("turning_away") or {}
                left = {each: held for each, held in pending.items() if each != session}
                self._memory.keep(name, turning_away=left or None)

        self._queue(name, run)

    def _end_notices(self: TaskActor) -> None:
        """Run the notices already queued, then join the notifiers; a stop calls it."""
        deadline = time.monotonic() + _NOTICE_JOIN_S
        self._hooks.end(deadline)
