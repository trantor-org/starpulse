"""The Star Map screens below In Progress laid out as suns: a phase's skills, rows of equal suns with no line between them,
and a machine's steps by the Board's own layout, a sun for each state and one line for each pair of states an event joins.
Each is worked out once per version of what it draws, as the Board is (`board_layout`)."""

import hashlib
import json
import math
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from functools import partial
from pathlib import Path
from typing import Any

from starpulse.views.model.board_layout import (
    CANVAS_SHAPES,
    CODE,
    COUNT_ROOM,
    LARGEST_TEXT,
    SUN_R,
    TASK_BAND,
    ZOOM_MIN,
    BoardLayout,
    label_scale,
    sun_texts,
)
from starpulse.views.model.held_layout import HeldLayout, Level, apart
from starpulse.views.model.phase_layout import branches_of

#: The sun of the tasks running none of a phase's skills: its id and name.
NO_SKILL = ("no-skill", "No Skill")
#: How many skill suns stand in a row.
_ACROSS = 4
#: The canvas shapes the skill suns are laid out for: the Board's, and a full HD window beside the navigator, whose height their rows fill.
_SKILL_SHAPES = (*CANVAS_SHAPES, (1670, 1080))
#: The largest zoom of a skill screen: few suns would otherwise be drawn with heavy outlines, wide orbits and large names.
_SKILL_ZOOM = 1.0
#: The least room a skill sun keeps for its name, so a phase of short names draws suns the size of the approved ones.
_SKILL_REACH = 67.0
#: The words of a skill's name that are written in capitals.
_ACRONYMS = {"cr": "CR", "ui": "UI"}
_CODE = hashlib.sha256(CODE.encode() + Path(__file__).read_bytes()).hexdigest()
_HELD: defaultdict[str, HeldLayout] = defaultdict(HeldLayout)


def steps_level(name: str, machine: Mapping[str, Any]) -> Level:
    """The screen of the steps of the machine `name`, as the page draws it."""
    suns = [(s["id"], s.get("name") or s["id"]) for s in machine["states"]]
    moves = dict.fromkeys((t["source"], t["target"]) for t in machine["transitions"] if t["source"] != t["target"])
    return _level(f"steps:{name}", _steps_laid_out, suns, list(moves))


def skill_levels(machines: Mapping[str, Mapping[str, Any]], phase: str | None) -> dict[str, Level]:
    """The skill screen of each phase of the machine `phase` that has skills, by the phase's state."""
    flow = machines.get(phase or "")
    if not flow:
        return {}
    return {
        state: _level(
            f"skills:{state}", _skills_laid_out, [NO_SKILL, *((s["machine"], _title(s["machine"])) for s in skills)]
        )
        for state, skills in branches_of(machines, flow).items()
    }


def _title(skill: str) -> str:
    return " ".join(_ACRONYMS.get(word, word.capitalize()) for word in skill.split("-"))


def _level(name: str, laid_out: Callable[..., list[dict[str, Any]]], *drawn: Sequence[tuple[str, str]]) -> Level:
    version = hashlib.sha256(json.dumps([_CODE, *drawn]).encode()).hexdigest()
    return Level(name, version, partial(apart, laid_out, *drawn), _HELD[name])


def _skills_laid_out(suns: Sequence[tuple[str, str]]) -> list[dict[str, Any]]:
    # a name takes two lines at most, over its count
    texts = [[way for way in sun_texts(name, str(COUNT_ROOM)) if len(way[0]) <= 3] for _, name in suns]
    widest = max(_SKILL_REACH, *(min(reach for _, reach in ways) for ways in texts))
    across = min(_ACROSS, len(suns))
    down = math.ceil(len(suns) / across)
    return [_rows(suns, texts, widest, (across, down), canvas) for canvas in _SKILL_SHAPES]


# the suns in rows of even cells, each as large as holds the widest name, at the largest zoom a cell holds one with its orbits
def _rows(
    suns: Sequence[tuple[str, str]],
    texts: Sequence[list[tuple[list[tuple[str, float, float, bool]], float]]],
    widest: float,
    cells: tuple[int, int],
    canvas: tuple[float, float],
) -> dict[str, Any]:
    across, down = cells
    room = 0.94 * min(canvas[0] / across, canvas[1] / down) - 16

    def sized(zoom: float) -> tuple[float, float, float]:
        unit = label_scale(zoom) * LARGEST_TEXT / zoom
        r = max(SUN_R, widest * unit)
        return unit, r, r - SUN_R + TASK_BAND + 6

    low, high = ZOOM_MIN, _SKILL_ZOOM
    for _ in range(30):
        zoom = (low + high) / 2
        low, high = (zoom, high) if 2 * sized(zoom)[2] * zoom <= room else (low, zoom)
    unit, r, reach = sized(low)
    width, height = 0.94 * canvas[0] / low, 0.94 * canvas[1] / low
    states = []
    for n, ((sun, _), ways) in enumerate(zip(suns, texts, strict=True)):
        lines = next(lines for lines, need in ways if need * unit <= r + 1e-6)
        states.append(
            {
                "id": sun,
                "x": (n % across + 0.5) * width / across,
                "y": (n // across + 0.5) * height / down,
                "r": r,
                "R": reach,
                "lines": [{"text": t, "size": size * unit, "y": y * unit, "sub": sub} for t, size, y, sub in lines],
            }
        )
    shape = {"lines": down, "shape": canvas[0] / canvas[1], "width": width, "height": height, "zoom": low}
    return {**shape, "states": _tenths(states), "paths": []}


def _steps_laid_out(suns: Sequence[tuple[str, str]], moves: Sequence[tuple[str, str]]) -> list[dict[str, Any]]:
    states: list[Mapping[str, Any]] = [{"id": i, "name": name, "initial": False, "final": False} for i, name in suns]
    joined: list[Mapping[str, Any]] = [{"source": a, "target": b} for a, b in moves]
    board = BoardLayout(states, joined, (), (), {})
    return [
        {**level, "states": _tenths(level["states"]), "paths": _tenths(_lines(level["paths"]))}
        for canvas in CANVAS_SHAPES
        for level in board.levels(canvas)
    ]


# the Board draws a path each way along one curve: a screen keeps the first, marked `both`
def _lines(paths: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    ways = {(p["source"], p["target"]) for p in paths}
    lines: dict[frozenset[str], dict[str, Any]] = {}
    for p in paths:
        both = (p["target"], p["source"]) in ways
        lines.setdefault(frozenset((p["source"], p["target"])), {**p, "both": both})
    return list(lines.values())


# a number to a tenth, so a read carries no more digits than the page can draw
def _tenths(value: Any) -> Any:
    if isinstance(value, float):
        return round(value, 1)
    if isinstance(value, dict):
        return {key: _tenths(held) for key, held in value.items()}
    return [_tenths(held) for held in value] if isinstance(value, list) else value


__all__ = ["skill_levels", "steps_level"]
