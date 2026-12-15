"""Board hooks of written moves, run in order on notifier threads."""

import time
from collections.abc import Callable
from typing import TYPE_CHECKING

from starpulse.actor.adapters.inbound import task_actor_shared as shared
from starpulse.actor.adapters.inbound.task_actor_shared import logger, note_hooked

if TYPE_CHECKING:  # annotation only
    from starpulse.actor.adapters.inbound.task_actor import TaskActor

_NOTICE_JOIN_S = 10.0


class NoticesMixin:
    def _notice(
        self: TaskActor,
        hook: Callable[[str], None],
        name: str,
        missed: str,
        on_failure: Callable[[], None] | None = None,
    ) -> None:
        """Queue the in-process wake of a task the actor just moved, to run after the move releases the actor's lock; a
        failure is logged, then `on_failure` runs."""
        note_hooked()

        def run() -> None:
            try:
                hook(name)
            except Exception:  # the move stands; a wake is not part of the write
                logger.exception("task actor: %s %s", name, missed)
                if on_failure is not None:
                    on_failure()

        self._queue(name, run)

    def queued(self: TaskActor, name: str, run: Callable[[], None]) -> None:
        """`_queue` for a caller off the actor, which sees no failure to retry: a `run` the locked database refused runs
        again after each of `LOCK_BACKOFF_S`, ahead of the task's later calls."""

        def retrying() -> None:
            for delay in shared.LOCK_BACKOFF_S:
                try:
                    return run()
                except Exception as error:
                    if not (isinstance(error, shared.Raced) or "database is locked" in str(error)):
                        raise
                    # adr-exempt: retry
                    time.sleep(delay)
            run()

        self._queue(name, retrying)

    def _queue(self: TaskActor, name: str, run: Callable[[], None]) -> None:
        """Run `run` on a notifier thread, after the actor's lock is released: after the task's notices queued before
        it, and alongside other tasks' notices, so a batch of releases does not wait one hook timeout per task."""
        self._hooks.queue(name, run)

    def _end_notices(self: TaskActor) -> None:
        """Run the notices already queued, then join the notifiers; a stop calls it."""
        deadline = time.monotonic() + _NOTICE_JOIN_S
        self._hooks.end(deadline)
        self._endings.end(deadline)  # after the notifiers, which queue ends
