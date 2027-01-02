"""Whether a new session process may start: its harness's session cap, pause and account room, and CPU and memory headroom.

Sessions asks only where a process would be started; a message to a live one and a card's move ask nothing. A refused
start is kept waiting in the `state` bucket (`start_requests`), where the actor that wants it and the scheduler that ranks Ready work read it.
"""

import threading
import time
from collections.abc import Callable, Collection, Mapping
from contextlib import AbstractContextManager, nullcontext
from datetime import datetime
from functools import cache
from typing import Any, NamedTuple

from starpulse.contracts.values.store_values import Dimension
from starpulse.event_log.asks import start_requests
from starpulse.event_log.state.bucket import Bucket

HEADROOM = (Dimension.CPU, Dimension.MEMORY)


class _Reads(NamedTuple):
    """What a check of room reads, each read on first ask and kept for that check."""

    waiting: Callable[[], Mapping[str, Mapping[str, Any]]]
    accounts: Callable[[str], bool]
    limits: Callable[[str], Mapping[Any, float]]
    probe: Callable[[], Mapping[Any, float]]
    holders: Callable[[str], Collection[str]]
    places: Callable[[], Mapping[str, tuple[Any, ...]]]
    opening: Callable[[str, str], str]
    selected: Callable[[], str]
    pauses: Callable[[], Mapping[str, Mapping[str, Any]]]

    def on(self, task: str, verb: str) -> str:
        """The harness `task`'s `verb` start opens on."""
        return self.opening(task, verb) or self.selected()


class Capacity:
    """`opening` names the harness a task's `verb` start is pinned to, "" for one that opens on the `selected` one, and
    the rest of a check is asked of the harness it opens on: `pauses` holds each paused harness's `{until, reason}`,
    `limits` holds its session cap as `sessions` beside the `cpu` and `memory` percent limits,
    `probe` the host's use of the latter two, `holders` the tasks that hold one of its session slots, `accounts` whether
    an account of it has room (its change is the caller's to wake on), `places` each task's place in the scheduler's
    admission order, and `holding` a block within which the settings behind `limits` are read once."""

    def __init__(
        self,
        state: Bucket,
        limits: Callable[[str], Mapping[Any, float]],
        probe: Callable[[], Mapping[Any, float]],
        holders: Callable[[str], Collection[str]],
        accounts: Callable[[str], bool] = lambda harness: True,
        places: Callable[[], Mapping[str, tuple[Any, ...]]] = dict,
        holding: Callable[[], AbstractContextManager[Any]] = nullcontext,
        opening: Callable[[str, str], str] = lambda task, verb: "",
        selected: Callable[[], str] = lambda: "",
        pauses: Callable[[], Mapping[str, Mapping[str, Any]]] = dict,
    ) -> None:
        self._state = state
        self._limits = limits
        self._probe = probe
        self._holders = holders
        self._accounts = accounts
        self._places = places
        self._holding = holding
        self._opening = opening
        self._selected = selected
        self._pauses = pauses
        self._reserved: dict[str, str] = {}  # each reserved slot, by task, to the harness it is pinned to, "" for none
        # admitted and still waiting until sent, so ahead of every held start of its harness
        self._sending: dict[str, str] = {}
        self._counted: set[str] = set()  # reserved, and seen among the holders since
        self._asking = threading.Lock()

    def admit(
        self, task: str, verb: str, slot: bool = True, keep: bool = False, reserve: bool = False, at_once: bool = False
    ) -> bool:
        """Whether `task`'s `verb` start may be sent now; a refused one is kept waiting, in the place it first had.

        `keep` leaves an admitted one waiting too until `withdraw`, so a start not yet sent survives a restart.
        `reserve` holds an admitted one's slot, for a start whose process the holders do not show at once, until they
        count it or `release` gives it back, so one freed slot admits one start; with `keep`, the scheduler's process
        reads that slot as the waiting start, which a later ask of the same verb leaves. `at_once` is a start asked for
        by hand or for a task already In Progress, which only want of an account holds: neither the session cap nor headroom does.
        """
        with self._asking:
            return self._admit(task, verb, slot, keep, reserve, at_once)

    def sent(self, task: str) -> None:
        """`task`'s admitted start went on: hold its slot, as a reserved one, until the holders count it or `release`."""
        with self._asking:
            if task in self._sending:
                self._reserved[task] = self._sending.pop(task)

    def hold(self, task: str, dimension: str) -> None:
        """Name the full `dimension` on `task`'s waiting pick, unless it was admitted and is being sent."""
        with self._asking:
            if task not in self._sending and task not in self._reserved:
                start_requests.mark_held(self._state, task, dimension)

    def restamp(self, task: str) -> None:
        """Keep on `task`'s refused start the harness it is pinned to now: a switch off its chat or a long pause since
        it was refused unpins it.

        It takes no lock: a write of a waiting start made under `_asking` can call this on the writing thread."""
        if (row := start_requests.waiting_of(self._state, task)) is None:
            return
        with self._holding():
            pinned = self._opening(task, row["verb"])
        if pinned != row.get("harness", ""):
            start_requests.mark_harness(self._state, task, row["verb"], pinned)  # swaps the row only if its verb holds

    def paused(self, task: str, verb: str) -> str | None:
        """Why the harness `task`'s `verb` start opens on is paused, None when it is not."""
        with self._holding():
            reads = self._reads(lambda: {})
            return self._pause(reads, reads.on(task, verb))

    def pause_kept(self) -> bool:
        """Whether a harness pause is kept. It can run out with no write, so a start it refused is tried again."""
        return bool(self._pauses())

    def release(self, task: str) -> bool:
        """Give back the slot held for `task`, whose start did not go on; whether one was held."""
        with self._asking:  # not between `sent` taking the task out of one map and putting it in the other
            self._counted.discard(task)
            return self._reserved.pop(task, None) is not None

    def _admit(self, task: str, verb: str, slot: bool, keep: bool, reserve: bool, at_once: bool) -> bool:
        with self._holding():
            reads = self._reads(lambda: start_requests.waiting(self._state))
            refused = self._judge(reads, task, slot, verb, at_once)
            pinned = reads.opening(task, verb)
        self._sending.pop(task, None)
        if refused is None and keep and slot:
            (self._reserved if reserve else self._sending)[task] = pinned
        kept = start_requests.waiting(self._state).get(task)
        if refused is None and not keep:
            if not (task in self._reserved and kept and kept["verb"] == verb and not kept["dimension"]):
                start_requests.stop_waiting(self._state, task)
            if reserve and slot:
                self._reserved[task] = pinned
            return True
        row = {
            **(kept or {}),
            "verb": verb,
            "at": kept["at"] if kept else time.time(),
            "slot": slot,
        }  # what its asker kept stays
        row["dimension"] = refused[0] if refused else ""
        row.pop("harness", None)
        if pinned:
            row["harness"] = pinned  # else the scheduler counts this waiting start against the selected harness's cap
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
            self._sending.pop(task, None)
            start_requests.stop_waiting(self._state, task, seen)

    def refused(self, task: str, slot: bool = True, verb: str = "", at_once: bool = False) -> tuple[str, str] | None:
        """The dimension with no room for `task`'s process and the reason that names it; none when it can start. `slot`
        is whether it counts against the session cap, `verb` the start asked for, else the one kept waiting, and `at_once`
        as `admit` takes it.

        A waiting task holds no slot. A slot that frees goes to the held starts of its harness other than the
        scheduler's picks, the one refused first first, then to the picks in the scheduler's admission order (operator,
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
            cache(self._opening),
            cache(self._selected),
            cache(self._pauses),
        )

    def _pause(self, reads: _Reads, on: str) -> str | None:
        row = reads.pauses().get(on)
        if row is None or row["until"] <= time.time():
            return None
        until = datetime.fromtimestamp(row["until"]).astimezone()
        return f"{on} is paused until {until:%a %H:%M %Z}: {row['reason']}"

    def _judge(self, reads: _Reads, task: str, slot: bool, verb: str, at_once: bool) -> tuple[str, str] | None:
        verb = verb or reads.waiting().get(task, {}).get("verb", "")
        on = reads.on(task, verb)
        if paused := self._pause(reads, on):
            return "accounts", paused  # held as for want of an account: `at_once` does not pass it
        if not reads.accounts(on):
            return "accounts", "no account headroom: every account is at its usage cap"
        if at_once:
            return None
        if slot and (full := self._cap_full(reads, task, verb, on)):
            return Dimension.SESSIONS, full
        limits, use = reads.limits(on), reads.probe()
        for name in HEADROOM:
            if use[name] >= limits[name]:
                return name, f"no {name} headroom: {use[name]:.0f}% used of a {limits[name]:.0f}% limit"
        return None

    def _ahead(self, reads: _Reads, task: str, verb: str, on: str) -> int:
        """How many held starts on the harness `on` take a slot of it before `task`'s `verb` start does."""
        waiting = reads.waiting()
        places = reads.places() if any(row["verb"] == "pick" for row in waiting.values()) else {}

        def place(name: str, verb: str, at: float) -> tuple[Any, ...]:
            if verb != "pick":
                return 0, at
            return (1, places[name]) if name in places else (2, at)

        mine = place(task, verb, waiting.get(task, {}).get("at", float("inf")))
        sending = task in self._sending  # asked again after its send failed: no held start passes it
        return sum(
            name != task
            and name not in self._reserved  # counted as live
            and (  # an `at_once` start goes once an account frees, whatever the cap
                row.get("at_once", False)
                or (
                    row["slot"]
                    and (name in self._sending or (not sending and place(name, row["verb"], row["at"]) < mine))
                )
            )
            and reads.on(name, row["verb"]) == on
            for name, row in waiting.items()
        )

    def _cap_full(self, reads: _Reads, task: str, verb: str, on: str) -> str | None:
        ahead = self._ahead(reads, task, verb, on)
        held = set(reads.holders(on))
        # a copy: a check outside `_asking` reads this while another thread reserves
        reserved = {name for name, pinned in list(self._reserved.items()) if (pinned or reads.selected()) == on}
        self._counted |= reserved & held
        gone = (self._counted & reserved) - held  # counted once, now out of the lane: its slot is free
        for name in gone:
            del self._reserved[name]
        self._counted -= gone
        live = len((held - reads.waiting().keys() | (reserved - gone)) - {task})
        cap = int(reads.limits(on)[Dimension.SESSIONS])
        return f"the board is full: {live} of {cap} task sessions are live" if live + ahead >= cap else None
