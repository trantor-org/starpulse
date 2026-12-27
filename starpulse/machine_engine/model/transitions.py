"""Where an event leaves a task: one machine's transitions by event."""

from collections import defaultdict
from collections.abc import Mapping

__all__ = ["Table", "tables"]


class Table:
    """One machine's transitions by event, to answer where an event leaves a task."""

    def __init__(self, machine: dict) -> None:
        self.initial = next(s["id"] for s in machine["states"] if s["initial"])
        self.declared = {s["id"] for s in machine["states"]}
        self.finals = {s["id"] for s in machine["states"] if s["final"]}
        #: the one event that begins a finished task again, where the machine names what opens a round; else any does
        self.opener = machine.get("starMap", {}).get("round")
        #: the events only the history keeps: they are placed nowhere
        self.unstepped = frozenset(machine.get("unstepped", ()))
        #: event -> source -> the states it leads to from there
        self.moves: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
        for t in machine["transitions"]:
            self.moves[t["event"]][t["source"]].add(t["target"])

    def read(self, state: str) -> str:
        """`state`, or for one the machine no longer declares, where the initial state leads: a task stored past the
        initial state is not sent back to it. The initial state itself when it leads to several states or none."""
        if state in self.declared:
            return state
        onward = {target for moves in self.moves.values() for target in moves.get(self.initial, ())} - {self.initial}
        return onward.pop() if len(onward) == 1 else self.initial

    def place(self, current: frozenset[str], event: str) -> frozenset[str]:
        """The states `event` leaves a task in when it may be in `current` (none: not yet placed); empty when the machine
        declares it from none of them. An event a state does not declare is refused, never placed from another state."""
        return frozenset(target for _, target in self.steps(current, event))

    def steps(self, current: frozenset[str], event: str) -> frozenset[tuple[str, str]]:
        """The declared `(source, target)` pairs `event` follows from the states a task may be in (none: not yet placed);
        a task in a final state may begin again from the initial one, by the `opener` alone where there is one."""
        here = frozenset(map(self.read, current)) or frozenset({self.initial})
        again = here & self.finals and self.opener in (None, event)
        sources = here | ({self.initial} if again else set())
        moves = {} if event in self.unstepped else self.moves.get(event, {})
        return frozenset((source, target) for source in sources for target in moves.get(source, ()))

    def target(self, current: str | None, event: str) -> str | None:
        """Where `event` leaves a task now at `current`, or None when the machine declares it from there nowhere definite."""
        placed = self.place(frozenset({current} if current else ()), event)
        return next(iter(placed)) if len(placed) == 1 else None


def tables(machines: Mapping[str, dict]) -> dict[str, Table]:
    """A table for each machine the page draws, the Board excepted: its tasks come from the projection."""
    return {name: Table(machine) for name, machine in machines.items() if name != "board"}
