"""Whether a new session process may start: the session cap, and CPU and memory headroom.

Sessions asks only where a process would be started; a message to a live one and a card's move ask nothing. A refused
start is kept waiting in the `state` bucket (`start_requests`), where the actor that wants it and the scheduler that ranks Ready work read it.
"""

import threading
import time
from collections.abc import Callable, Collection, Mapping

from starpulse.event_log import start_requests
from starpulse.event_log.bucket import Bucket

HEADROOM = ("cpu", "memory")


class Capacity:
    """`limits` holds the session cap as `sessions` beside the `cpu` and `memory` percent limits, `probe` the host's use
    of the latter two, `holders` the tasks that hold a session slot, and `accounts` whether a Claude account has room
    (its change is the caller's to wake on)."""

    def __init__(
        self,
        state: Bucket,
        limits: Callable[[], Mapping[str, float]],
        probe: Callable[[], Mapping[str, float]],
        holders: Callable[[], Collection[str]],
        accounts: Callable[[], bool] = lambda: True,
    ) -> None:
        self._state = state
        self._limits = limits
        self._probe = probe
        self._holders = holders
        self._accounts = accounts
        self._reserved: set[str] = set()
        self._counted: set[str] = set()  # reserved, and seen among the holders since
        self._asking = threading.Lock()

    def admit(self, task: str, verb: str, slot: bool = True, keep: bool = False, reserve: bool = False) -> bool:
        """Whether `task`'s `verb` start may be sent now; a refused one is kept waiting, in the place it first had.

        `keep` leaves an admitted one waiting too until `withdraw`, so a start not yet sent survives a restart.
        `reserve` holds an admitted one's slot, for a start whose process the holders do not show at once, until they
        count it or `release` gives it back, so one freed slot admits one start.
        """
        with self._asking:
            return self._admit(task, verb, slot, keep, reserve)

    def release(self, task: str) -> None:
        """Give back the slot `admit` reserved for `task`: its start did not go on."""
        self._reserved.discard(task)
        self._counted.discard(task)

    def _admit(self, task: str, verb: str, slot: bool, keep: bool, reserve: bool) -> bool:
        refused = self.refused(task, slot)
        if refused is None and not keep:
            start_requests.stop_waiting(self._state, task)
            if reserve and slot:
                self._reserved.add(task)
            return True
        kept = start_requests.waiting(self._state).get(task)
        row = {
            **(kept or {}),
            "verb": verb,
            "at": kept["at"] if kept else time.time(),
            "slot": slot,
        }  # what its asker kept stays
        row["dimension"] = refused[0] if refused else ""
        if row != kept:  # each write wakes every waiter's retry
            start_requests.wait(self._state, task, row)
        return refused is None

    def withdraw(self, task: str, seen: str | None = "") -> None:
        """Stop `task`'s start waiting: it was sent, or is no longer needed. A caller that decided from the verb it
        read, None for none waiting, passes it as `seen`, and a start kept under another verb since then stays."""
        self.release(task)
        with self._asking:
            if seen == "" or start_requests.waiting(self._state).get(task, {}).get("verb") == seen:
                start_requests.stop_waiting(self._state, task)

    def refused(self, task: str, slot: bool = True) -> tuple[str, str] | None:
        """The dimension with no room for `task`'s process and the reason that names it; none when it can start. `slot`
        is whether it counts against the session cap.

        A waiting task holds no slot, and a slot that frees goes to the start refused first.
        """
        if not self._accounts():
            return "accounts", "no account headroom: every Claude account is at its usage cap"
        if slot and (full := self._cap_full(task)):
            return "sessions", full
        limits, use = self._limits(), self._probe()
        for name in HEADROOM:
            if use[name] >= limits[name]:
                return name, f"no {name} headroom: {use[name]:.0f}% used of a {limits[name]:.0f}% limit"
        return None

    def _cap_full(self, task: str) -> str | None:
        waiting = start_requests.waiting(self._state)
        mine = waiting.get(task, {}).get("at", float("inf"))
        earlier = sum(name != task and row["slot"] and row["at"] < mine for name, row in waiting.items())
        held = set(self._holders())
        self._counted |= self._reserved & held
        gone = self._counted - held  # counted once, now out of the lane: its slot is free
        self._reserved -= gone
        self._counted -= gone
        live = len((held | self._reserved) - waiting.keys() - {task})
        cap = int(self._limits()["sessions"])
        return f"{live} of {cap} task sessions are live" if live + earlier >= cap else None
