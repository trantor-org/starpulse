"""Delivery: what the bridge does with the events waiting on a session's consumer.

A pass lists the consumers with messages waiting, and for each one the `Route` knows a way to reach (the runtime builds
it from the sessions' registrations) fetches a batch and hands it over. The batch is acknowledged only when the handler
took it; otherwise the server redelivers it after its ack wait, so a one-shot deadline at the consumer's ack wait runs
the next pass. A consumer with no route is not touched and its events stay on it until a route is registered.

Each waiting consumer is handled on its own thread, since asking whether its session runs can take as long as that
session's machine takes to answer. No consumer is handled twice at once, and no session is handed two batches at once.

A pass runs when `wake` is called (the bridge published an entry, or a session registered its route), when a
deadline fires, and again after each acknowledged batch, which may have left events waiting.
"""

import logging
import threading
import time
from collections.abc import Callable, Collection
from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Any, Protocol
from weakref import WeakValueDictionary

from starpulse.bridge.following.consumers import all_consumers, subscription_of
from starpulse.bridge.following.durable import lag as backlog
from starpulse.bridge.publishing.publisher import Publisher, Unavailable
from starpulse.bridge.subjects.naming import INCIDENT
from starpulse.bridge.subjects.subscriptions import covers
from starpulse.event_log.outbox.stream import Lag
from starpulse.event_log.wakes.deadlines import Deadlines
from starpulse.event_log.wakes.wake import RETRY_DELAY, StopEvent
from starpulse.harness.model.harness import SESSION_EVENTS

__all__ = ["Event"]

logger = logging.getLogger(__name__)

_BATCH = 100
#: A holder's resume, a move and feedback are one-time wakes: the consumer's `LAST_PER_SUBJECT` start replays the
#: last of each published within the stream's 90 day max age, and a move before the claim is history to the session it
#: then wakes in the lane it left. A policy's line is one too: its session is subscribed ahead of it, so a consumer made
#: later, as for a resumed session, is owed none.
ONE_TIME = (".holder_resume", ".moved", ".feedback", ".policy_line")
_FETCH_TIMEOUT_S = 0.2


def _one_time(subject: str) -> bool:
    """A holder's resume, a move and an incident, which a session subscribing after it was published has nothing to do with."""
    return subject.endswith(ONE_TIME) or subject.startswith(INCIDENT)


def session_event(subject: str) -> bool:
    """Whether `subject` is a task's session event (`tool_used`, `session_stopped` and the rest), which a session hears only
    through a subscription that names it."""
    parts = subject.split(".")
    return parts[2:3] == ["task"] and parts[-1].upper() in SESSION_EVENTS


def _named(subject: str, asked: set[str]) -> bool:
    event = subject.rsplit(".", 1)[-1]
    return any(held.endswith(f".{event}") and covers(held, subject) for held in asked)


@dataclass(frozen=True)
class Event:
    subject: str
    body: bytes
    #: Whether a subject the consumer subscribed names this event itself, rather than only a wildcard covering it.
    named: bool = True
    #: The origins (a task, `explicit`, `default`) of the consumer's subscription whose subjects cover this event.
    origins: frozenset[str] = frozenset()


@dataclass(frozen=True)
class Fetched:
    events: list[Event]
    ack: Callable[[], None]


class Mailbox(Protocol):
    def waiting(self) -> dict[str, float]:
        """The consumers with messages waiting, each with the ack wait the server redelivers an unacknowledged one after."""

    def fetch(self, name: str) -> Fetched: ...


Handler = Callable[[list[Event]], bool]


class Turns:
    """One lock per session, kept only while a handover holds or awaits it."""

    def __init__(self) -> None:
        self._locks: WeakValueDictionary[str, Any] = WeakValueDictionary()
        self._guard = threading.Lock()

    def __call__(self, session: str) -> AbstractContextManager[object]:
        with self._guard:
            if (turn := self._locks.get(session)) is None:
                turn = self._locks[session] = threading.RLock()  # a handover may ask for its own session's again
            return turn


@dataclass(frozen=True)
class Routed:
    """How one consumer's events are handed over: by `hand`, holding `turn`, which every consumer that reaches the same
    session shares (a replaced session's takes its successor's route), so they are handed theirs one at a time."""

    turn: AbstractContextManager[object]
    hand: Handler

    def __call__(self, events: list[Event]) -> bool:
        return self.hand(events)


Route = Callable[[str], Routed | None]


class Delivery:
    def __init__(
        self,
        mailbox: Mailbox,
        route: Route,
        *,
        clock: Callable[[], float] = time.time,
        running: Callable[[str], bool] = lambda _name: False,
        held: Callable[[str], bool] = lambda _name: True,
        halted: Callable[[Collection[str]], Collection[str]] = lambda _names: (),
        busy: Callable[[str], bool] = lambda _name: False,
    ) -> None:
        self._mailbox, self._route, self._clock = mailbox, route, clock
        self._running, self._held, self._halted, self._busy = running, held, halted, busy
        self._stuck: set[str] = set()
        self._unrouted: set[str] = set()
        self._woken = threading.Event()
        self._asked = object()  # replaced by each `wake`
        self._handling: dict[str, threading.Thread] = {}
        self._guard = threading.Lock()
        self._deadlines = Deadlines(lambda _name: self.wake(), clock=clock)

    def wake(self) -> None:
        self._asked = object()
        self._woken.set()

    def stuck(self) -> list[str]:
        """The consumers whose events could not be handed over when last tried: the metrics read each one's backlog."""
        with self._guard:
            return sorted(self._stuck)

    def once(self) -> None:
        """One pass, returning when every consumer it started is done with."""
        for thread in self._start_pass():
            thread.join()

    def _start_pass(self) -> list[threading.Thread]:
        """Handle each waiting consumer not already being handled on its own thread, so one whose session's machine is
        slow to answer holds no other. Those `halted` picks hold a stopped task: their events wait for the thaw, looked
        for each ack wait, and they are not stuck."""
        asked = self._asked
        with self._guard:
            handled = set(self._handling)  # one that ends during the read is left to the pass its end wakes
        waiting = self._mailbox.waiting()
        halted = self._halted(waiting) if waiting else ()
        started = []
        with self._guard:
            self._stuck &= waiting.keys() - set(halted)
            for name, ack_wait in waiting.items():
                if name in halted:
                    self._deadlines.arm(name, self._clock() + ack_wait)
                elif name not in handled:
                    thread = threading.Thread(
                        target=self._handle, args=(name, ack_wait, asked), name=f"bridge-delivery-{name}", daemon=True
                    )
                    thread.start()
                    self._handling[name] = thread
                    started.append(thread)
        return started

    def _handle(self, name: str, ack_wait: float, asked: object) -> None:
        taken = False
        try:
            taken = self._deliver(name, ack_wait)
        except Unavailable as exc:
            logger.warning("delivery: the NATS server did not answer for %s: %s", name, exc)
            self._deadlines.arm(name, self._clock() + RETRY_DELAY)
        except Exception:  # noqa: BLE001 — one session's failure never stops delivery to the rest
            logger.exception("delivery: session %s failed", name)
            self._deadlines.arm(name, self._clock() + ack_wait)
        finally:
            with self._guard:
                del self._handling[name]
            # the batch may have left events waiting, and a pass since may have left this consumer to this thread
            if taken or self._asked is not asked:
                self._woken.set()

    def _deliver(self, name: str, ack_wait: float) -> bool:
        """Hand one consumer's events over; whether it acknowledged a batch. It is stuck while `held` says an open task names its session as holder and
        its handler cannot take them, or it has no route and `running` says it runs: that holder is live and is not told.
        Any other session, such as one its task replaced, is no one's to tell. One `busy` picks takes nothing now."""
        if self._busy(name):
            self._judge(name, stuck=False)
            self._deadlines.arm(name, self._clock() + ack_wait)
            return False
        handler = self._route(name)
        if handler is None:
            if name not in self._unrouted:
                self._unrouted.add(name)
                logger.warning("delivery: consumer %s has events waiting and no session route", name)
            self._judge(name, stuck=self._running(name) and self._held(name))
            return False
        self._unrouted.discard(name)
        try:
            with handler.turn:
                fetched = self._mailbox.fetch(name)
                if fetched.events and handler(fetched.events):
                    fetched.ack()
                    self._judge(name, stuck=False)
                    return True
        except Unavailable:
            raise
        except Exception:  # noqa: BLE001 — a failed handover is tried again after the ack wait
            logger.exception("delivery: session %s failed", name)
        self._judge(name, stuck=self._held(name))
        self._deadlines.arm(name, self._clock() + ack_wait)
        return False

    def _judge(self, name: str, *, stuck: bool) -> None:
        with self._guard:
            (self._stuck.add if stuck else self._stuck.discard)(name)

    def run(self, stop: StopEvent) -> None:
        """Pass over the consumers each time woken, and once at start, until `stop` is set, without waiting for the
        handovers a pass starts; a pass that failed (the server did not answer) is tried again after `RETRY_DELAY`."""
        stop.listen(self._woken.set)
        self._deadlines.start(stop, thread_name="bridge-delivery-deadlines")
        self._woken.set()
        while True:
            self._woken.wait()
            self._woken.clear()  # a wake during the pass below runs the next pass
            if stop.is_set():
                break
            try:
                self._start_pass()
            except Unavailable as exc:
                logger.warning("delivery: the NATS server did not answer: %s", exc)
            except Exception:  # noqa: BLE001 — a failed pass never ends delivery
                logger.exception("delivery: a pass failed")
            else:
                continue
            # adr-exempt: retry
            stop.wait(RETRY_DELAY)
            self._woken.set()
        with self._guard:
            handling = list(self._handling.values())
        for thread in handling:  # the link they acknowledge over closes once this returns
            thread.join()


class JetStreamMailbox:
    """The consumers of one stream over a `Publisher`'s connection."""

    def __init__(self, link: Publisher, stream: str) -> None:
        self._link, self._stream = link, stream
        # the link runs one operation at a time, and its wait budget counts the queue for it: queue outside the budget
        self._one = threading.Lock()

    def waiting(self) -> dict[str, float]:
        async def read(js):  # noqa: ANN001, ANN202
            # every event wakes a pass, and few of hundreds of consumers have anything waiting
            return await all_consumers(
                js, self._stream, lambda raw: raw.get("num_pending") or raw.get("num_ack_pending")
            )

        return {info.name: info.config.ack_wait for info in self._link.run(read)}

    def lag(self, consumer: str) -> Lag:
        return self._link.run(lambda js: backlog(js, self._stream, consumer))

    def fetch(self, name: str, leave: Callable[[Event], bool] = lambda _event: False) -> Fetched:
        """A batch waiting on `name`, less the events `leave` picks: those stay unacknowledged, so the server delivers them
        again after the ack wait."""
        held = []
        asked: set[str] = set()
        origins: dict[str, set[str]] = {}

        async def read(js):  # noqa: ANN001, ANN202
            pull = await js.pull_subscribe_bind(name, self._stream)
            try:
                batch = await pull.fetch(_BATCH, timeout=_FETCH_TIMEOUT_S)
                info = await js.consumer_info(self._stream, name)
                # not the filters: they leave out a named subject a wildcard also covers
                origins.update(subscription_of(info).origins)
                asked.update(*origins.values())
                for message in batch:
                    if info.created and _one_time(message.subject) and message.metadata.timestamp < info.created:
                        await message.ack()
                    else:
                        held.append(message)
            except TimeoutError:  # nats-py raises the builtin, not its own, when the reply lands after the window
                pass
            finally:
                await pull.unsubscribe()

        with self._one:
            self._link.run(read)

        taken: list[Any] = []
        events: list[Event] = []
        for message in held:
            covering = frozenset(
                o for o, subjects in origins.items() if any(covers(s, message.subject) for s in subjects)
            )
            event = Event(message.subject, message.data, _named(message.subject, asked), covering)
            if not leave(event):
                taken.append(message)
                events.append(event)

        async def acknowledge(js):  # noqa: ANN001, ANN202, ARG001
            for message in taken:
                await message.ack()

        def ack() -> None:
            with self._one:
                self._link.run(acknowledge)

        return Fetched(events, ack)
