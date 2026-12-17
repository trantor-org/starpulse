"""What the Star Map's first frame draws of the machines' rows, built by the server from each row's place alone: each
Task's step and how many rows sit at each state of each machine, so the first read carries no row and no trail."""

from collections import defaultdict
from collections.abc import Iterable, Mapping
from typing import Any

#: A row's place: its machine, subject, state and the epoch it last moved (`BoardFeed.places`).
Place = tuple[str, str, str, float]


def steps(
    places: Iterable[Place], machines: Mapping[str, Mapping[str, Any]], lanes: Mapping[str, str]
) -> dict[str, dict]:
    """Each Task of `lanes` (its Board state by key) with a step: the deepest machine linked down from its Board state
    that it has a row in, and that row's state and time. A machine that records only some phase moves is passed by:
    from a row naming no linked machine with a row, or no row, the newest row of any machine linked there is taken."""
    held: dict[str, dict[str, tuple[str, float]]] = defaultdict(dict)
    for machine, task, state, at in places:
        if task in lanes:
            held[task][machine] = (state, at)
    links = {link["state"]: link["machine"] for link in machines["board"].get("submachines", ())}
    found = {}
    for task, rows in held.items():
        if (root := links.get(lanes[task])) and (step := _step(rows, machines, root)):
            found[task] = step
    return found


def _step(rows: Mapping[str, tuple[str, float]], machines: Mapping[str, Mapping[str, Any]], root: str) -> dict | None:
    chain: list[str] = []

    def down(source: str, at: tuple[str, float] | None) -> str | None:
        linked = [
            link["machine"]
            for link in machines.get(source, {}).get("submachines", ())
            if (at is None or link["state"] == at[0]) and link["machine"] != root and link["machine"] not in chain
        ]
        held = [name for name in linked if name in rows]
        return max(held, key=lambda name: rows[name][1]) if held else None

    row = rows.get(root)
    machine, deeper = root, down(root, row) or down(root, None)
    while deeper:
        chain.append(deeper)
        machine, row = deeper, rows[deeper]
        deeper = down(machine, row)
    return None if row is None else {"machine": machine, "state": row[0], "at": row[1]}


def counts(places: Iterable[Place], lanes: Mapping[str, str]) -> dict[str, dict[str, dict[str, int]]]:
    """How many rows sit at each state of each machine, under the Board state of each row's Task (`""` for a run's row, or
    a Task off the Board): a machine several Board states open, or CI, shows under each only its own Tasks' rows."""
    tally: dict[str, dict[str, dict[str, int]]] = defaultdict(lambda: defaultdict(lambda: defaultdict(int)))
    for machine, task, state, _ in places:
        if machine != "board":
            tally[lanes.get(task, "")][machine][state] += 1
    return {host: {machine: dict(states) for machine, states in by.items()} for host, by in tally.items()}


def moves(rows: Iterable[Mapping[str, Any]]) -> list[dict]:
    """Each step of `rows` (their trails already cut to the last hour) as one move: the Recent rail's lines."""
    return [
        {
            "machine": row["machine"],
            "task": row["task"],
            "event": step["event"],
            "from": trail[n - 1]["state"] if n else None,
            "to": step["state"],
            "at": step["at"],
        }
        for row in rows
        for trail in (row["trail"],)
        for n, step in enumerate(trail)
    ]
