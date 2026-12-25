"""The layout of the Star Map's In Progress level: the phases of the phase machine laid out as suns. Where a phase sits
depends on the machines alone, so it is worked out once per version of them as the Board is (`board_layout`)."""

import hashlib
import json
import math
from collections.abc import Mapping
from functools import partial
from pathlib import Path
from typing import Any

from starpulse.views.model.board_layout import CANVAS_SHAPES, CODE, BoardLayout
from starpulse.views.model.board_route import Body, rim
from starpulse.views.model.held_layout import HeldLayout, Level, apart

# lazy: the layout's own interpreter loads this module, and this loads extensions it cannot
lazy from starpulse.views.model.machine_shape import BOARD

#: How far a branch's first station stands off its sun's rim, and the gap between its stations, in sky units.
BRANCH_GAP = 26
STATION_GAP = 22
#: The gap between the entry paths, or the exit paths, off one phase's sun.
EDGE_GAP = 36
#: How far past a sun's footprint its edge paths start, as the Board's paths do.
_RIM = 4
_CODE = hashlib.sha256(CODE.encode() + Path(__file__).read_bytes()).hexdigest()
HELD = HeldLayout()


def progress_layout(
    machines: Mapping[str, Mapping[str, Any]], roles: Mapping[str, Any], phase: str | None
) -> list[dict[str, Any]]:
    """The level's layout for these machines, held once worked out; empty when the Board declares no phase machine."""
    level = progress_of(machines, roles, phase)
    return [] if level is None else level.layout()


def progress_of(machines: Mapping[str, Mapping[str, Any]], roles: Mapping[str, Any], phase: str | None) -> Level | None:
    """The In Progress level for these machines; none when the Board declares no phase machine."""
    inputs = _inputs(machines, roles, phase)
    return None if inputs is None else _level(inputs)


def _qa(machines: Mapping[str, Mapping[str, Any]], flow: Mapping[str, Any]) -> dict[str, str] | None:
    """The machine that declares a lens round (its `star_map`), with the phase of `flow` that first links it."""
    for link in flow.get("submachines", ()):
        if "round" in machines.get(link["machine"], {}).get("starMap", {}):
            return {"machine": link["machine"], "phase": link["state"]}
    return None


def _lenses(machines: Mapping[str, Mapping[str, Any]], qa: Mapping[str, str] | None) -> list[str]:
    """The lenses of the qa machine, in the order it awaits them: each state that is neither final nor a `_dirty` wait."""
    states = machines[qa["machine"]]["states"] if qa else ()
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
        # a state's name is its id with one capital, which spells the qa phase wrong
        {"id": s["id"], "name": "QA" if s["name"] == "Qa" else s["name"], "initial": s["initial"], "final": False}
        for s in flow["states"]
        if not s.get("final")
    ]
    ids = {s["id"] for s in states}
    pairs = dict.fromkeys((t["source"], t["target"]) for t in flow["transitions"] if t["source"] != t["target"])
    transitions = [{"source": a, "target": b, "event": ""} for a, b in pairs if a in ids and b in ids]
    working, shown = roles["working"], [*(roles.get("lanes") or ()), roles.get("done")]
    board = machines[BOARD]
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
    qa = _qa(machines, flow)
    return {
        "states": states,
        "transitions": transitions,
        "branches": branches_of(machines, flow),
        "edges": edges,
        "qa": qa,
        "lenses": _lenses(machines, qa),
    }


def branches_of(machines: Mapping[str, Mapping[str, Any]], flow: Mapping[str, Any]) -> dict[str, list[dict[str, Any]]]:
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


def _level(inputs: dict[str, Any]) -> Level:
    version = hashlib.sha256(json.dumps([_CODE, inputs], sort_keys=True, default=str).encode()).hexdigest()
    return Level("in-progress", version, partial(apart, _laid_out, inputs), HELD)  # lane-rule: a level's name, no lane


def _laid_out(inputs: dict[str, Any]) -> list[dict[str, Any]]:
    board = BoardLayout(inputs["states"], inputs["transitions"], (), (), _moons(inputs))
    levels = [level for canvas in CANVAS_SHAPES for level in board.levels(canvas)]
    return [{**level, "branches": _stations(level, inputs), "edges": _edges(level, inputs)} for level in levels]


def _moons(inputs: dict[str, Any]) -> dict[str, list[str]]:
    """The side machines of each phase, as the room a sun keeps round it for a machine's moons, and the qa lenses, which circle the
    qa sun at a moon's distance."""
    beside = {phase: [branch["machine"] for branch in branches] for phase, branches in inputs["branches"].items()}
    if inputs["lenses"]:
        phase = inputs["qa"]["phase"]
        beside[phase] = [*beside.get(phase, ()), *inputs["lenses"]]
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
