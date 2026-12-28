"""How each lifecycle machine is entered and where it nests.

The page draws the In Progress machine across the top and every machine entered from it as a row. A machine's
**ties** say where it is entered from: *declared* by a `Submachine` on another machine's state, or a *dag* launch.
Its **parent** is the machine its declared tie enters it from, else the In Progress machine.

`derive` is pure over the snapshot's `flows`.
"""

from collections.abc import Mapping, Sequence
from typing import Any

from starpulse.contracts.values.state_values import TieKind

__all__ = ["derive"]


def derive(entries: Sequence[Mapping[str, Any]]) -> dict[str, dict]:
    """Each machine's `ties`, `parent` and `chain`, by machine name.

    The In Progress machine is the Board's first submachine; with none, no machine nests and every `parent` is None.
    A tie is `{kind, machine, state, dag, when}`: `machine` and `state` name where it enters from (None for a
    DAG launch, which names `dag` instead). A machine's ties lead with the declared ones, then the launches; the
    first declared tie is the leading one. `chain` is the machines above it outermost first.
    """
    machines = {f["name"]: f for f in entries if f["name"] != "board"}
    board = next((f["machine"] for f in entries if f["name"] == "board"), {})
    first = (board.get("submachines") or [{}])[0].get("machine")
    ip = first if first in machines else None

    ties = _Ties()
    for name, f in machines.items():
        for link in f["machine"].get("submachines", []):
            if link["machine"] in machines and link["machine"] != ip:
                ties.add(link["machine"], name, link["state"], TieKind.DECLARED, None, link.get("when", ""))
    for dag, launch in (board.get("launches") or {}).items():
        if child := next((n for n in (launch.get("machine"), launch.get("skill")) if n in machines), None):
            ties.add(child, None, None, TieKind.DAG, dag)

    leading = {n: ties.leading(n) for n in machines if n != ip}
    up = _nesting(machines, ip, leading)

    def chain(name: str) -> list[str]:
        return [] if up[name] in (None, ip) else [*chain(up[name]), up[name]]

    return {
        name: {
            "ties": ties.of(name),
            "parent": None if name == ip else up[name],
            "chain": [] if name == ip else chain(name),
        }
        for name in machines
    }


class _Ties:
    """Every tie found, one per (child, kind, machine, state, dag), in the order they were found."""

    def __init__(self) -> None:
        self._all: dict[tuple, dict] = {}

    def add(
        self, child: str, machine: str | None, state: str | None, kind: str, dag: str | None, when: str = ""
    ) -> dict:
        return self._all.setdefault(
            (child, kind, machine, state, dag),
            {
                "kind": kind,
                "machine": machine,
                "state": state,
                "dag": dag,
                "when": when,
            },
        )

    def of(self, child: str) -> list[dict]:
        found = [tie for key, tie in self._all.items() if key[0] == child]
        return [*(t for t in found if t["kind"] != TieKind.DAG), *(t for t in found if t["kind"] == TieKind.DAG)]

    def leading(self, child: str) -> dict | None:
        return next((t for t in self.of(child) if t["kind"] != TieKind.DAG), None)


def _nesting(
    machines: Mapping[str, Any], ip: str | None, leading: Mapping[str, dict | None]
) -> dict[str | None, str | None]:
    """Each machine's parent: where its leading tie enters it from, else the In Progress machine; a loop breaks to the latter."""
    if ip is None:
        return dict.fromkeys(machines)
    up: dict[str | None, str | None] = {}
    for name in machines:
        origin = (leading.get(name) or {}).get("machine")
        up[name] = origin if origin and origin != name and origin in machines and origin != ip else ip
    for name in machines:
        if name == ip:
            continue
        seen, parent = 0, up[name]
        while parent not in (ip, None, name) and seen < len(machines):
            parent, seen = up[parent], seen + 1
        if parent == name:
            up[name] = ip
    return up
