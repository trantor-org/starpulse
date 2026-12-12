"""A lane's entry effects: what entering a lane does to a task, whichever writer moves it.

`[[board.entry]]` lists them. Each is `{lane, set}`: `lane` is the state whose entry fires it and `set` a table of front
matter fields to fill when the task holds none. `model` and `effort` are its fields, `{matrix = true}` the cell the board's
`default_profiles` give the task's `kind` and `size` fields (nothing when it lacks either, and the lane's rules then
judge the task as it is). A cell is a table, `{model = "standard", effort = "high"}`. A `profile` field, as a config written
before the split names it, fills both.
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

__all__ = ["Cells", "Effect", "default_cell", "entered", "load"]

_ENTRY_KEYS = {"lane", "set"}
#: The fields a matrix value fills, each by the part of the cell that fills it.
_FILLED = ("model", "effort")
#: The field a config written before the split fills the cell by: it fills both parts.
_LEGACY = "profile"

Cells = Mapping[str, Mapping[str, Mapping[str, str]]]


def default_cell(task: Mapping[str, Any], defaults: Cells) -> Mapping[str, str]:
    """The board's default `model` and `effort` for the task's `kind` and `size` fields, empty when the task or the
    defaults lack them."""
    kind, size = task.get("kind"), task.get("size")
    return defaults.get(str(kind), {}).get(str(size), {}) if kind and size else {}


@dataclass(frozen=True)
class Effect:
    """On entering `lane`, a task with no `field` gets what `fill` returns for its front matter, when it returns any."""

    lane: str
    field: str
    fill: Callable[[Mapping[str, Any]], object | None]


def _parts(field: str) -> tuple[str, ...]:
    return _FILLED if field == _LEGACY else (field,)


def _matrix(defaults: Cells, part: str) -> Callable[[Mapping[str, Any]], object | None]:
    return lambda front: default_cell(front, defaults).get(part)


def keyed(label: object) -> str:
    """The key a board with no machine reads from a state name: the name in any case."""
    return str(label or "").strip().casefold()


def load(declared: object, defaults: Cells) -> tuple[Effect, ...]:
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
            if field not in (*_FILLED, _LEGACY):
                raise ValueError(f"{where}: an entry fills `model` or `effort`, not `{field}`")
            if value != {"matrix": True}:
                raise ValueError(f"{where}: {field} takes `{{matrix = true}}`")
            effects += [Effect(lane.strip(), part, _matrix(defaults, part)) for part in _parts(field)]
    return tuple(effects)


def entered(
    effects: Sequence[Effect],
    front: Mapping[str, Any],
    earlier: Mapping[str, Any] | None,
    key_of: Callable[[object], str | None] = keyed,
) -> Mapping[str, Any]:
    """`front` with the fields the effects of the lane it now holds fill, when the write moved the task into it from
    `earlier` (None for a create); `front` itself when it fills none. `key_of` reads the key a status or an effect's lane names."""
    lane = key_of(front.get("status")) or keyed(front.get("status"))
    if earlier is not None and (key_of(earlier.get("status")) or keyed(earlier.get("status"))) == lane:
        return front
    filled = dict(front)
    for effect in effects:
        if (key_of(effect.lane) or keyed(effect.lane)) == lane and not filled.get(effect.field):
            value = effect.fill(filled)
            if value is not None:
                filled[effect.field] = value
    return front if filled == front else filled
