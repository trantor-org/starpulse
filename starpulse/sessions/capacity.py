"""Whether a new session process may start: the session cap, and CPU and memory headroom.

Sessions asks only where a process would be started; a message to a live one and a card's move ask nothing. A refused
start is kept waiting in the `state` bucket (`start_requests`), where the actor that wants it and the scheduler that ranks Ready work read it.
"""

import threading
import time
from collections.abc import Callable, Collection, Mapping
from contextlib import AbstractContextManager, nullcontext
from functools import cache
from typing import Any, NamedTuple

from starpulse.contracts.values.store_values import Dimension
from starpulse.event_log.asks import start_requests
from starpulse.event_log.state.bucket import Bucket

HEADROOM = (Dimension.CPU, Dimension.MEMORY)


class _Reads(NamedTuple):
    """What a check of room reads, each read on first ask and kept for that check."""

    waiting: Callable[[], Mapping[str, Mapping[str, Any]]]
    accounts: Callable[[], bool]
    limits: Callable[[], Mapping[Any, float]]
    probe: Callable[[], Mapping[Any, float]]
    holders: Callable[[], Collection[str]]
    places: Callable[[], Mapping[str, tuple[Any, ...]]]


class Capacity:
    """`limits` holds the session cap as `sessions` beside the `cpu` and `memory` percent limits, `probe` the host's use
    of the latter two, `holders` the tasks that hold a session slot, `accounts` whether an account has room
    (its change is the caller's to wake on), `places` each task's place in the scheduler's admission order, and
    `holding` a block within which the settings behind `limits` are read once."""

    def __init__(
        self,
        state: Bucket,
        limits: Callable[[], Mapping[Any, float]],
        probe: Callable[[], Mapping[Any, float]],
        holders: Callable[[], Collection[str]],
        accounts: Callable[[], bool] = lambda: True,
        places: Callable[[], Mapping[str, tuple[Any, ...]]] = dict,
        holding: Callable[[], AbstractContextManager[Any]] = nullcontext,
    ) -> None:
        self._state = state
        self._limits = limits
        self._probe = probe
        self._holders = holders
        self._accounts = accounts
        self._places = places
        self._holding = holding
        self._reserved: set[str] = set()
        self._sending: set[str] = set()  # admitted and still waiting until sent, so ahead of every held start
        self._counted: set[str] = set()  # reserved, and seen among the holders since
        self._asking = threading.Lock()

    def admit(
        self, task: str, verb: str, slot: bool = True, keep: bool = False, reserve: bool = False, at_once: bool = False
    ) -> bool:
        """Whether `task`'s `verb` start may be sent now; a refused one is kept waiting, in the place it first had.

        `keep` leaves an admitted one waiting too until `withdraw`, so a start not yet sent survives a restart.
        `reserve` holds an admitted one's slot, for a start whose process the holders do not show at once, until they
        count it or `release` gives it back, so one freed slot admits one start; with `keep`, the scheduler's process
        reads that slot as the waiting start, which a later ask of the same verb leaves. `at_once` is a start for a task
        already In Progress, which only want of an account holds: neither the session cap nor headroom does.
        """
        with self._asking:
            return self._admit(task, verb, slot, keep, reserve, at_once)

    def sent(self, task: str) -> None:
        """`task`'s admitted start went on: hold its slot, as a reserved one, until the holders count it or `release`."""
        with self._asking:
            if task in self._sending:
                self._sending.discard(task)
                self._reserved.add(task)

    def hold(self, task: str, dimension: str) -> None:
        """Name the full `dimension` on `task`'s waiting pick, unless it was admitted and is being sent."""
        with self._asking:
            if task not in self._sending | self._reserved:
                start_requests.mark_held(self._state, task, dimension)

    def release(self, task: str) -> bool:
        """Give back the slot held for `task`, whose start did not go on; whether one was held."""
        with self._asking:  # not between `sent` taking the task out of one set and putting it in the other
            held = task in self._reserved
            self._reserved.discard(task)
            self._counted.discard(task)
            return held

    def _admit(self, task: str, verb: str, slot: bool, keep: bool, reserve: bool, at_once: bool) -> bool:
        refused = self.refused(task, slot, verb, at_once)
        self._sending.discard(task)
        if refused is None and keep and slot:
            (self._reserved if reserve else self._sending).add(task)
        kept = start_requests.waiting(self._state).get(task)
        if refused is None and not keep:
            if not (task in self._reserved and kept and kept["verb"] == verb and not kept["dimension"]):
                start_requests.stop_waiting(self._state, task)
            if reserve and slot:
                self._reserved.add(task)
            return True
        row = {
            **(kept or {}),
            "verb": verb,
            "at": kept["at"] if kept else time.time(),
            "slot": slot,
        }  # what its asker kept stays
        row["dimension"] = refused[0] if refused else ""
        row.pop("at_once", None)
        if kept and kept["verb"] != verb:
            row.pop("silence_recorded", None)  # it was said of the other start
        if at_once:
            row["at_once"] = True
        if row != kept:  # each write wakes every waiter's retry
            start_requests.wait(self._state, task, row)
        return refused is None

    def withdraw(self, task: str, seen: str | None = "") -> None:
        """Stop `task`'s start waiting: it was sent, or is no longer needed. A caller that decided from the verb it
        read, None for none waiting, passes it as `seen`, and a start kept under another verb since then stays. A slot
        held for a start already sent stays held."""
        with self._asking:
            self._sending.discard(task)
            start_requests.stop_waiting(self._state, task, seen)

    def refused(self, task: str, slot: bool = True, verb: str = "", at_once: bool = False) -> tuple[str, str] | None:
        """The dimension with no room for `task`'s process and the reason that names it; none when it can start. `slot`
        is whether it counts against the session cap, `verb` the start asked for, else the one kept waiting, and `at_once`
        as `admit` takes it.

        A waiting task holds no slot. A slot that frees goes to the held starts other than the scheduler's picks, the
        one refused first first, then to the picks in the scheduler's admission order (operator,
        cmsg_019WJqG7auaaKTngHuXMpbwE5QZKWWLkND2ojp3o6rMxVm).
        """
        with self._holding():
            return self._judge(self._reads(lambda: start_requests.waiting(self._state)), task, slot, verb, at_once)

    def refusals(self, waiting: Mapping[str, Mapping[str, Any]]) -> dict[str, tuple[str, str]]:
        """Each task of `waiting` with no room for its start, as `refused` answers it, reading once for them all."""
        with self._holding():
            reads = self._reads(lambda: waiting)
            judged = {
                name: self._judge(reads, name, row["slot"], row["verb"], row.get("at_once", False))
                for name, row in waiting.items()
            }
        return {name: refused for name, refused in judged.items() if refused}

    def _reads(self, waiting: Callable[[], Mapping[str, Mapping[str, Any]]]) -> _Reads:
        return _Reads(
            cache(waiting),
            cache(self._accounts),
            cache(self._limits),
            cache(self._probe),
            cache(self._holders),
            cache(self._places),
        )

    def _judge(self, reads: _Reads, task: str, slot: bool, verb: str, at_once: bool) -> tuple[str, str] | None:
        if not reads.accounts():
            return "accounts", "no account headroom: every account is at its usage cap"
        if at_once:
            return None
        if slot and (full := self._cap_full(reads, task, verb)):
            return Dimension.SESSIONS, full
        limits, use = reads.limits(), reads.probe()
        for name in HEADROOM:
            if use[name] >= limits[name]:
                return name, f"no {name} headroom: {use[name]:.0f}% used of a {limits[name]:.0f}% limit"
        return None

    def _ahead(self, reads: _Reads, task: str, verb: str) -> int:
        """How many held starts take a slot before `task`'s `verb` start does."""
        waiting = reads.waiting()
        places = reads.places() if any(row["verb"] == "pick" for row in waiting.values()) else {}

        def place(name: str, verb: str, at: float) -> tuple[Any, ...]:
            if verb != "pick":
                return 0, at
            return (1, places[name]) if name in places else (2, at)

        kept = waiting.get(task, {})
        mine = place(task, verb or kept.get("verb", ""), kept.get("at", float("inf")))
        sending = task in self._sending  # asked again after its send failed: no held start passes it
        return sum(
            name != task
            and name not in self._reserved  # counted as live
            and (  # a start for a task In Progress goes once an account frees, whatever the cap
                row.get("at_once", False)
                or (
                    row["slot"]
                    and (name in self._sending or (not sending and place(name, row["verb"], row["at"]) < mine))
                )
            )
            for name, row in waiting.items()
        )

    def _cap_full(self, reads: _Reads, task: str, verb: str) -> str | None:
        ahead = self._ahead(reads, task, verb)
        held = set(reads.holders())
        self._counted |= self._reserved & held
        gone = self._counted - held  # counted once, now out of the lane: its slot is free
        self._reserved -= gone
        self._counted -= gone
        live = len((held - reads.waiting().keys() | self._reserved) - {task})
        cap = int(reads.limits()[Dimension.SESSIONS])
        return f"the board is full: {live} of {cap} task sessions are live" if live + ahead >= cap else None
