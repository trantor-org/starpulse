"""A lane's entry effects: what entering a lane does to a task, whichever writer moves it.

`[[board.entry]]` lists them. Each is `{lane, set}`: `lane` is the state whose entry fires it and `set` a table of front
matter fields to fill when the task holds none. `model` and `effort` are its fields, `{matrix = true}` the cell the board's
`default_profiles` give the task's `kind` and `size` fields (nothing when it lacks either, and the lane's rules then
judge the task as it is). A cell is a table, `{model = "standard", effort = "high"}`.

A criterion opening `Operator approved the render:` lifts a `standard` cell to `deep`, `high`. An edit adding one in
such a lane re-fills a task still on its plain cell; a task in any other lane, In Progress included, keeps its model.
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from starpulse.board.model.acceptance import RENDER_APPROVAL

__all__ = ["Budgets", "Cells", "Effect", "default_cell", "entered", "load"]

_ENTRY_KEYS = {"lane", "set"}
#: The fields a matrix value fills, each by the part of the cell that fills it.
_FILLED = ("model", "effort")
_RENDER_CELL = {"model": "deep", "effort": "high"}

Cells = Mapping[str, Mapping[str, Mapping[str, str]]]
#: Minutes by a task's `kind` then `size` field.
Budgets = Mapping[str, Mapping[str, float]]


def default_cell(task: Mapping[str, Any], defaults: Cells) -> Mapping[str, str]:
    """The board's default `model` and `effort` for the task's `kind` and `size` fields, lifted by a render approval among
    its `acceptance_criteria`, empty when the task or the defaults lack them."""
    kind, size = task.get("kind"), task.get("size")
    cell = defaults.get(str(kind), {}).get(str(size), {}) if kind and size else {}
    return _RENDER_CELL if cell.get("model") == "standard" and _approves_render(task) else cell


def _approves_render(task: Mapping[str, Any]) -> bool:
    marker = RENDER_APPROVAL.casefold()
    return any(str(text).strip().casefold().startswith(marker) for text in task.get("acceptance_criteria") or ())


@dataclass(frozen=True)
class Effect:
    """On entering `lane`, a task with no `field` gets what `fill` returns for its front matter, when it returns any."""

    lane: str
    field: str
    fill: Callable[[Mapping[str, Any]], object | None]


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
            if field not in _FILLED:
                raise ValueError(f"{where}: an entry fills `model` or `effort`, not `{field}`")
            if value != {"matrix": True}:
                raise ValueError(f"{where}: {field} takes `{{matrix = true}}`")
            effects.append(Effect(lane.strip(), field, _matrix(defaults, field)))
    return tuple(effects)


def entered(
    effects: Sequence[Effect],
    front: Mapping[str, Any],
    earlier: Mapping[str, Any] | None,
    key_of: Callable[[object], str | None] = keyed,
    criteria: Sequence[str] | None = None,
) -> Mapping[str, Any]:
    """`front` with the fields the effects of the lane it now holds fill, when the write moved the task into it from
    `earlier` (None for a create) or added a render approval in it; `front` itself when it fills none. `key_of` reads the
    key a status or an effect's lane names, and `criteria` are the written task's when `front` does not hold them."""

    def key(status: object) -> str:
        return key_of(status) or keyed(status)

    def of(lane: str) -> list[Effect]:
        return [effect for effect in effects if key(effect.lane) == lane]

    seen = front if criteria is None else {**front, "acceptance_criteria": criteria}
    lane = key(front.get("status"))
    was = None if earlier is None else key(earlier.get("status"))
    filled = dict(front)
    if earlier is not None and of(str(was)) and _approves_render(seen) and not _approves_render(earlier):
        plain = {**front, "acceptance_criteria": ()}
        if all(front.get(effect.field) == earlier.get(effect.field) == effect.fill(plain) for effect in of(lane)):
            filled |= {effect.field: effect.fill(seen) for effect in of(lane)}
    if was != lane:
        for effect in of(lane):
            if not filled.get(effect.field) and (value := effect.fill(seen)) is not None:
                filled[effect.field] = value
    return front if filled == front else filled
