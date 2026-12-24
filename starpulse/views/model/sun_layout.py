"""The Star Map screens below In Progress laid out as suns by the Board's own layout: a phase's skills, a sun each with no
line between them, and a machine's steps, a sun for each state and one line for each pair of states an event joins. Each
is worked out once per version of what it draws, as the Board is (`board_layout`)."""

import hashlib
import json
from collections import defaultdict
from collections.abc import Mapping, Sequence
from functools import partial
from pathlib import Path
from typing import Any

from starpulse.views.model.board_layout import CANVAS_SHAPES, CODE, BoardLayout
from starpulse.views.model.held_layout import HeldLayout, Level, apart
from starpulse.views.model.phase_layout import branches_of

#: The sun of the tasks running none of a phase's skills: its id and name.
NO_SKILL = ("no-skill", "No Skill")
#: The words of a skill's name that are written in capitals.
_ACRONYMS = {"cr": "CR", "ui": "UI"}
_CODE = hashlib.sha256(CODE.encode() + Path(__file__).read_bytes()).hexdigest()
_HELD: defaultdict[str, HeldLayout] = defaultdict(HeldLayout)


def steps_level(name: str, machine: Mapping[str, Any]) -> Level:
    """The screen of the steps of the machine `name`, as the page draws it."""
    suns = [(s["id"], s.get("name") or s["id"]) for s in machine["states"]]
    moves = dict.fromkeys((t["source"], t["target"]) for t in machine["transitions"] if t["source"] != t["target"])
    return _level(f"steps:{name}", suns, list(moves))


def skill_levels(machines: Mapping[str, Mapping[str, Any]], phase: str | None) -> dict[str, Level]:
    """The skill screen of each phase of the machine `phase` that has skills, by the phase's state."""
    flow = machines.get(phase or "")
    if not flow:
        return {}
    return {
        state: _level(f"skills:{state}", [NO_SKILL, *((s["machine"], _title(s["machine"])) for s in skills)], [])
        for state, skills in branches_of(machines, flow).items()
    }


def _title(skill: str) -> str:
    return " ".join(_ACRONYMS.get(word, word.capitalize()) for word in skill.split("-"))


def _level(name: str, suns: Sequence[tuple[str, str]], moves: Sequence[tuple[str, str]]) -> Level:
    version = hashlib.sha256(json.dumps([_CODE, suns, moves]).encode()).hexdigest()
    return Level(name, version, partial(apart, _laid_out, suns, moves), _HELD[name])


def _laid_out(suns: Sequence[tuple[str, str]], moves: Sequence[tuple[str, str]]) -> list[dict[str, Any]]:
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
