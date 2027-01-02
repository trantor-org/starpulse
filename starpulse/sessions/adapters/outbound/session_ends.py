"""The end of each registered session, however it came: a kill or crash runs no hook, so its machine tells of it.

A session opened through an account's adapter is waited for there. One opened through none is looked up in its harness's
listing. One that died while no process of StarPulse watched is found at the first `sync`, by its row, which still tells
no end. Nothing here runs on a timer: `sync` is called as sessions register, as the bridge handles an event and as an
account's route comes back. A session whose row tells its end is asked after no more.
"""

import logging
import threading
import time
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence

from starpulse.event_log.wakes.wake import StopEvent
from starpulse.sessions.adapters.outbound.account_routes import Holding
from starpulse.sessions.ports.multiplexer import MultiplexerError

logger = logging.getLogger(__name__)

#: A listed process: its pid, beside the account whose machine runs it where that machine is not this one.
type Process = int | tuple[str, int]


class SessionEnds:
    """Calls `ended(session, pid)` once for each run of a session that is over, with its process where that is known.
    `holding` answers a session an adapter opened. `listed` answers each process the harness runs here now, to its
    session, among those of the sessions given, or None when it cannot tell. `unended` answers every id of a session
    that ran on a machine it can be asked of, oldest first, while its row tells no end, and `before` is who was
    registered at the start, whom one joins that is not yet seen running while its machine cannot be read. `told` answers those of the sessions given whose row tells their end, in one read, as hundreds may be registered, and `unread` whether `listed` could not
    answer for one of the ids, which is then asked again. `reopened` says whether an adapter's
    session was closed to be started again since a time, so that its end there is none."""

    def __init__(
        self,
        ended: Callable[[str, Process | None], None],
        holding: Callable[[str], Holding | None],
        listed: Callable[[Collection[str]], Mapping[Process, str] | None],
        stop: StopEvent,
        unended: Callable[[str], Sequence[str]] = lambda _session: (),
        before: Iterable[str] = (),
        told: Callable[[Collection[str]], Collection[str]] = lambda _sessions: (),
        unread: Callable[[Collection[str]], bool] = lambda _ids: False,
        reopened: Callable[[str, float], bool] = lambda _session, _began: False,
    ) -> None:
        self._ended, self._holding, self._listed, self._stop = ended, holding, listed, stop
        self._unended, self._told, self._unread = unended, told, unread
        self._reopened = reopened
        self._before = set(before)
        self._awaited: set[tuple[int, str]] = set()
        self._seen: dict[Process, str] = {}
        self._watched: set[str] = set()
        self._lock = threading.Lock()

    def unwatched(self, sessions: Iterable[str]) -> bool:
        """Whether one of `sessions` still runs by its row and the last `sync` was not given it: only a session looked at
        while it runs can have its end told."""
        with self._lock:
            watched = set(self._watched)
        unseen = set(sessions) - watched
        return bool(unseen.difference(self._told(unseen)))

    def sync(self, sessions: Collection[str]) -> None:
        # one whose end is told is left out, so it counts as unwatched once it is resumed
        # one of `before` may have lost its registration since
        named = {*sessions, *self._before}
        over = set(self._told(named))
        with self._lock:
            self._watched = set(sessions) - over
        here = set()
        for session in named - over:
            if (held := self._holding(session)) is None:
                here.add(session)
                continue
            if held.ended:  # an end already on its row is no news
                continue
            key = (id(held.route), held.name)
            with self._lock:
                if key in self._awaited:
                    continue
                self._awaited.add(key)
            threading.Thread(
                target=self._await, args=(key, session, held), name=f"session-end-{held.name}", daemon=True
            ).start()
        self._look(here)

    def _await(self, key: tuple[int, str], session: str, held: Holding) -> None:
        try:
            began = time.time()
            if not self._over(held):
                return
            if self._reopened(session, began):  # closed to be started again: the next sync waits on that one
                with self._lock:
                    self._watched.discard(session)
            else:
                # a branch or resume may have renamed the conversation while it ran
                now = self._holding(session)
                self._tell(now.ids[-1] if now else session, None)
        except MultiplexerError as error:  # a route that is down says nothing of its sessions
            logger.warning("cannot tell when session %s ends: %s", session, error)
        except Exception:
            logger.exception("cannot tell when session %s ends", session)
        finally:  # once its end is told, or a sync meanwhile would tell it again
            with self._lock:
                self._awaited.discard(key)

    def _over(self, held: Holding) -> bool:
        # a machine that tells of no end is asked, as it is at each sync
        return held.route.ended(held.name, self._stop) or (
            not self._stop.is_set() and not held.route.running(held.name)
        )

    def _look(self, here: set[str]) -> None:
        with self._lock:
            # the listing costs a process of its own, so it is asked only while one of them can still end
            known = here.union(self._seen.values())
            if not known.difference(self._told(known)):
                self._before = set()
                return
            # by process, as a branch gives a running one another id, and by id, as a resume gives it another process
            if (listed := self._listed(known)) is None:
                return
            running = set(listed.values())
            over: dict[str, Process | None] = {}
            undecided: dict[Process, str] = {}
            for pid, session in self._seen.items():
                if pid in listed or not running.isdisjoint(ids := (session, *self._unended(session))):
                    continue
                if self._unread(ids):
                    undecided[pid] = session
                else:
                    over[session] = pid
            for session in self._before & here:
                if (ids := self._unended(session)) and running.isdisjoint(ids) and not self._unread(ids):
                    over.setdefault(ids[-1], None)
            found = {pid: name for pid, name in listed.items() if pid in self._seen or name in known}
            self._seen = {**undecided, **found}
            # one no check could look for yet is asked by its row once its machine can be read, as at the start
            self._before = {each for each in here if self._unread((each,)) and each not in self._seen.values()}
        for session, pid in over.items():
            self._tell(session, pid)

    def _tell(self, session: str, pid: Process | None) -> None:
        with self._lock:
            self._watched.discard(session)
        try:
            self._ended(session, pid)
        except Exception:
            logger.exception("session %s: its end was not published", session)
