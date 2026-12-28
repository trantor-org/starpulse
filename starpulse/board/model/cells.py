"""The board's model and effort matrix, and the `[[board.entry]]` effects that fill a task from it on entering a lane.

`[[board.entry]]` lists the effects. Each is `{lane, set}`: `lane` is the state whose entry fires it and `set` a table of
front matter fields to fill when the task holds none. `model` and `effort` are its fields, `{matrix = true}` the cell the
board's `default_profiles` give the task's `kind` and `size` fields (nothing when it lacks either, and the lane's rules
then judge the task as it is). A cell is a table, `{model = "standard", effort = "high"}`.

A criterion opening with the board's `render_approval` phrase lifts a `standard` cell to `deep`, `high`. An edit adding one in
such a lane re-fills a task still on its plain cell; a task in any other lane, In Progress included, keeps its model.
"""

import json
from collections.abc import Mapping
from functools import lru_cache
from types import MappingProxyType
from typing import Any, NamedTuple

import _starpulse_board

__all__ = ["Budgets", "Cells", "Effect", "Matrix", "default_cell", "keyed", "load", "render_approval_of"]

_ENTRY_KEYS = {"lane", "set"}
#: The fields a matrix value fills, each by the part of the cell that fills it.
_FILLED = ("model", "effort")

Cells = Mapping[str, Mapping[str, Mapping[str, str]]]
#: Minutes by a task's `kind` then `size` field.
Budgets = Mapping[str, Mapping[str, float]]


class Matrix(dict[str, Mapping[str, Mapping[str, str]]]):
    """The board's `default_profiles` with the `render_approval` phrase that lifts a cell of them."""

    def __init__(self, cells: Cells, render_approval: str = "") -> None:
        super().__init__(cells)
        self.render_approval = render_approval


def render_approval_of(defaults: Cells) -> str:
    """The render approval phrase of `defaults`, empty for cells that carry none."""
    return getattr(defaults, "render_approval", "")


class Effect(NamedTuple):
    """On entering `lane`, a task with no `field` takes its matrix cell's."""

    lane: str
    field: str


# kept by its inputs: a card read asks once a card, and crossing into the crate costs a hundred lookups
@lru_cache(maxsize=4096)
def _lifted(
    kind: str, size: str, criteria: tuple[str, ...], cell: tuple[tuple[str, str], ...], phrase: str
) -> Mapping[str, str]:
    read = {"kind": kind, "size": size, "acceptance_criteria": criteria}
    lifted = _starpulse_board.default_cell(json.dumps(read), json.dumps({kind: {size: dict(cell)}}), phrase)
    return MappingProxyType(json.loads(lifted) or {})


def default_cell(task: Mapping[str, Any], defaults: Cells) -> Mapping[str, str]:
    """The board's default `model` and `effort` for the task's `kind` and `size` fields, lifted by a render approval among
    its `acceptance_criteria`, empty when the task or the defaults lack them."""
    kind, size = str(task.get("kind") or ""), str(task.get("size") or "")
    if (held := defaults.get(kind, {}).get(size)) is None:
        return {}
    criteria = tuple(each for each in task.get("acceptance_criteria") or () if isinstance(each, str))
    return _lifted(kind, size, criteria, tuple(held.items()), render_approval_of(defaults))


def keyed(label: object) -> str:
    """The key a board with no machine reads from a state name: the name in any case."""
    return str(label or "").strip().casefold()


def load(declared: object) -> tuple[Effect, ...]:
    """The effects a `[board] entry` setting declares, in order; one the board cannot read is a ValueError naming it."""
    if not isinstance(declared, list):
        raise ValueError("board: entry must be a list of tables, `[[board.entry]]`")
    effects = []
    for number, spec in enumerate(declared):
        where = f"board: entry[{number}]"
        if not isinstance(spec, dict) or spec.keys() != _ENTRY_KEYS:
            raise ValueError(f"{where}: an effect is a table with `lane` and `set`")
        lane, fields = spec["lane"], spec["set"]
        if not isinstance(lane, str) or not lane.strip():
            raise ValueError(f"{where}: `lane` is a state name")
        if not isinstance(fields, dict) or not fields:
            raise ValueError(f"{where}: `set` is a table of fields to fill")
        for field, value in fields.items():
            if field not in _FILLED:
                raise ValueError(f"{where}: an entry fills `model` or `effort`, not `{field}`")
            if value != {"matrix": True}:
                raise ValueError(f"{where}: {field} takes `{{matrix = true}}`")
            effects.append(Effect(lane.strip(), field))
    return tuple(effects)
