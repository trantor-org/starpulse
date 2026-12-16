"""The Star Map's In Progress level: the phases of the phase machine laid out as suns, and each working Task with its phase,
side machine and, in qa, its round and lens states. Where a phase sits depends on the machines alone, so it is worked out once
per version of them as the Board is (`board_layout`); which Task stands where is read on each request."""

import hashlib
import itertools
import json
import math
import threading
from collections.abc import Mapping, Sequence
from typing import Any

from starpulse.board.model.board_feed import BoardFeed
from starpulse.views.model.board_layout import CANVAS_SHAPES, BoardLayout
from starpulse.views.model.board_route import Body, rim

#: The phase, and the machine of its own, whose lenses review a Task.
QA = "qa"
ROUND_STARTED = "ROUND_STARTED"
#: How far a branch's first station stands off its sun's rim, and the gap between its stations, in sky units.
BRANCH_GAP = 26
STATION_GAP = 22
#: The gap between the entry paths, or the exit paths, off one phase's sun.
EDGE_GAP = 36
#: How far past a sun's footprint its edge paths start, as the Board's paths do.
_RIM = 4
_VERDICT = {
    "LENS_PASSED": "PASS",
    "LENS_UPHELD": "CHANGES",
    "LENS_DISPUTED": "CHANGES",
    "LENS_TIMED_OUT": "TIMED_OUT",
    "LENS_SKIPPED": "skipped",
}
_held: dict[str, list[dict[str, Any]]] = {}
_computing = threading.Lock()


def progress_model(feed: BoardFeed, cards: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """The In Progress level of `feed`'s Board as the View model carries it: the layout held for its machines, and each of
    `cards` that is working, empty when the Board declares no phase machine."""
    roles = feed.roles.wire()
    inputs = _inputs(feed.machines, roles, feed.phase_machine)
    if inputs is None:
        return {"layout": [], "lenses": [], "tasks": []}
    lenses = _lenses(feed.machines)
    working = [card for card in cards if card.get("state") == roles["working"]]
    ids = {state["id"] for state in inputs["states"]}
    first = next((state["id"] for state in inputs["states"] if state.get("initial")), inputs["states"][0]["id"])
    branches = {branch["machine"] for beside in inputs["branches"].values() for branch in beside}
    phases = {
        card["id"]: card.get("phase")
        if card.get("phase") in ids
        else first  # an unknown phase orbits the entry, as on the Board
        for card in working
    }
    in_qa = [task for task, phase in phases.items() if phase == QA]
    rows = feed.machine_rows(QA, in_qa)
    rounds = feed.event_counts(QA, ROUND_STARTED, in_qa)  # a row's trail keeps twelve steps, a round records eleven
    tasks = []
    for card in working:
        task = card["id"]
        running = (card.get("skill") or {}).get("name")  # the machine the Task runs: a side machine is a branch
        branch, station = (running, card.get("substate")) if running in branches else (None, None)
        in_round = phases[task] == QA
        tasks.append(
            {
                "id": task,
                "phase": phases[task],
                "branch": branch,
                "station": station,
                "round": max(rounds.get(task, 0), 1) if in_round else None,
                "lenses": lens_states(rows[task]["trail"] if task in rows else (), lenses) if in_round else None,
            }
        )
    return {"layout": _layout(inputs), "lenses": lenses, "tasks": tasks}


def warm(machines: Mapping[str, Mapping[str, Any]], roles: Mapping[str, Any], phase: str | None) -> None:
    """Lay the level out now, so the first read of it finds it held."""
    if (inputs := _inputs(machines, roles, phase)) is not None:
        _layout(inputs)


def lens_states(trail: Sequence[Mapping[str, Any]], lenses: Sequence[str]) -> dict[str, str]:
    """Each lens's state in a qa row's last round: the verdict a step
    recorded for the lens its row stood at, else running once its `<LENS>_STARTED` step is recorded, else queued."""
    starts = [i for i, step in enumerate(trail) if step["event"] == ROUND_STARTED]
    states = dict.fromkeys(lenses, "queued")
    started = {f"{lens.upper()}_STARTED": lens for lens in lenses}
    for before, step in itertools.pairwise(trail[starts[-1] :] if starts else ()):
        if (running := started.get(step["event"])) and states[running] == "queued":
            states[running] = "running"
        lens = before["state"].removesuffix("_dirty")  # the lens a verdict is for is the one the round stood at
        if step["event"] in _VERDICT and lens in states:
            states[lens] = _VERDICT[step["event"]]
    return states


def _lenses(machines: Mapping[str, Mapping[str, Any]]) -> list[str]:
    """The lenses of the qa machine, in the order it awaits them: each state that is neither final nor a `_dirty` wait."""
    states = machines.get(QA, {}).get("states", ())
    return [s["id"] for s in states if not s.get("final") and not s["id"].endswith("_dirty")]


def _inputs(
    machines: Mapping[str, Mapping[str, Any]], roles: Mapping[str, Any], phase: str | None
) -> dict[str, Any] | None:
    """What the layout reads, as plain data: the phase machine's phases and the flow between them, each side machine under its
    phase, and the Board states that enter or leave the working state, joined to the first phase and the last."""
    flow = machines.get(phase or "")
    if not flow or not roles.get("working"):
        return None
    states = [
        {"id": s["id"], "name": s["name"], "initial": s["initial"], "final": False}
        for s in flow["states"]
        if not s.get("final")
    ]
    ids = {s["id"] for s in states}
    pairs = dict.fromkeys((t["source"], t["target"]) for t in flow["transitions"] if t["source"] != t["target"])
    transitions = [{"source": a, "target": b, "event": ""} for a, b in pairs if a in ids and b in ids]
    working, shown = roles["working"], [*(roles.get("lanes") or ()), roles.get("done")]
    board = machines["board"]
    names = {s["id"]: s.get("name") or s["id"] for s in board["states"]}
    first = next((s["id"] for s in states if s.get("initial")), states[0]["id"])
    edges = [
        {"side": side, "state": other, "name": names[other], "phase": first if side == "entry" else states[-1]["id"]}
        for side, ends in (("entry", ("source", "target")), ("exit", ("target", "source")))
        for other in dict.fromkeys(
            t[ends[0]]
            for t in board["transitions"]
            if t[ends[1]] == working and t[ends[0]] != working and t[ends[0]] in shown
        )
    ]
    lenses = _lenses(machines) if QA in ids else []
    return {
        "states": states,
        "transitions": transitions,
        "branches": _branches(machines, flow),
        "edges": edges,
        "lenses": lenses,
    }


def _branches(machines: Mapping[str, Mapping[str, Any]], flow: Mapping[str, Any]) -> dict[str, list[dict[str, Any]]]:
    """The side machines of each phase: a machine its link declares no exits for runs beside the phase it is linked at, and so does
    one the phase's own machine links so; a link with exits is the phase's own machine."""
    found: dict[str, list[dict[str, Any]]] = {}
    seen: set[str] = set()

    def grow(link: Mapping[str, Any], phase: str) -> None:
        if link["machine"] not in seen and link["machine"] in machines:
            seen.add(link["machine"])
            count = len(machines[link["machine"]]["states"])
            found.setdefault(phase, []).append({"machine": link["machine"], "count": count})

    for link in flow.get("submachines", ()):
        if not link.get("exits"):
            grow(link, link["state"])
            continue
        for child in machines.get(link["machine"], {}).get("submachines", ()):
            if not child.get("exits"):
                grow(child, link["state"])
    return found


def _layout(inputs: dict[str, Any]) -> list[dict[str, Any]]:
    key = hashlib.sha256(json.dumps(inputs, sort_keys=True, default=str).encode()).hexdigest()
    with _computing:
        if key not in _held:
            _held.clear()
            board = BoardLayout(inputs["states"], inputs["transitions"], (), (), _moons(inputs))
            levels = [level for canvas in CANVAS_SHAPES for level in board.levels(canvas)]
            _held[key] = [
                {**level, "branches": _stations(level, inputs), "edges": _edges(level, inputs)} for level in levels
            ]
        return _held[key]


def _moons(inputs: dict[str, Any]) -> dict[str, list[str]]:
    """The side machines of each phase, as the room a sun keeps round it for a machine's moons, and the qa lenses, which circle the
    qa sun at a moon's distance."""
    beside = {phase: [branch["machine"] for branch in branches] for phase, branches in inputs["branches"].items()}
    if inputs["lenses"]:
        beside[QA] = [*beside.get(QA, ()), *inputs["lenses"]]
    return beside


def _stations(level: Mapping[str, Any], inputs: dict[str, Any]) -> list[dict[str, Any]]:
    """Each side machine's stations, in the order of its states, in a row off its sun: the machines of a phase fan across the half of the
    sky below it. A point holds a tenth of a unit, so a read carries no more digits than the page can draw."""
    out = []
    for sun in level["states"]:
        beside = inputs["branches"].get(sun["id"], ())
        for i, branch in enumerate(beside):
            turn = math.pi * (i + 1) / (len(beside) + 1)
            reach = [sun["r"] + BRANCH_GAP + n * STATION_GAP for n in range(branch["count"])]
            stations = [_point(sun["x"] + math.cos(turn) * r, sun["y"] + math.sin(turn) * r) for r in reach]
            out.append({"machine": branch["machine"], "phase": sun["id"], "stations": stations})
    return out


def _point(x: float, y: float) -> dict[str, float]:
    return {"x": round(x, 1), "y": round(y, 1)}


def _edges(level: Mapping[str, Any], inputs: dict[str, Any]) -> list[dict[str, Any]]:
    """The Board's entries and exits as straight paths between a phase's sun and the pane's left or right edge, the paths of one
    side fanned a gap apart about the sun's height: the first phase is the leftmost and the last the rightmost, so nothing lies between."""
    suns = {s["id"]: Body(s["id"], s["x"], s["y"], s["R"], s["R"] + _RIM) for s in level["states"]}
    out = []
    for side, x in (("entry", 0.0), ("exit", level["width"])):
        mine = [e for e in inputs["edges"] if e["side"] == side]
        for i, edge in enumerate(mine):
            sun = suns[edge["phase"]]
            end = (x, sun.y + (i - (len(mine) - 1) / 2) * EDGE_GAP)
            start = rim(sun, end)
            ends = [start, end] if side == "exit" else [end, start]
            bends = [ends[0], ((start[0] + end[0]) / 2, (start[1] + end[1]) / 2), ends[1]]
            out.append({**edge, "bends": [_point(px, py) for px, py in bends]})
    return out
