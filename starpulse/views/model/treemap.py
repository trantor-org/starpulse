"""The Clusters layout: the circular Voronoi treemap of the Clusters View model, on the unit circle.

Each group of cells is a power diagram of the polygon that holds it, one cell per node, each area following its task
count; a cell of a diagram in a convex polygon is convex, so every group tiles its parent exactly. The diagram is
StarPulse's Rust extension's `tile` (`starpulse/rust`): this module walks the tree and calls it once per group. It
seeds and iterates deterministically, so the same tree yields the same polygons."""

import math
from collections.abc import Iterator
from typing import Any

from _starpulse_layout import tile

Point = tuple[float, float]
Polygon = list[Point]

_SIDES = 64
#: The circle's radius, short enough that a coordinate rounded to `_PLACES` stays inside the unit circle.
_RADIUS = 1 - 1e-8
_PLACES = 8

CIRCLE: Polygon = [
    (_RADIUS * math.cos(2 * math.pi * side / _SIDES), _RADIUS * math.sin(2 * math.pi * side / _SIDES))
    for side in range(_SIDES)
]


def outline(model: dict[str, Any]) -> None:
    """Give every sector and cell of the Clusters `model` its `polygon`, and every cell its `own`: the sectors tile
    the circle and a sector's roots tile the sector, each by its task `count`. A task holding others tiles its cell
    with its `own` cell, one task, and the cells of the tasks it holds; a task holding none has no `own`, its
    `polygon` being its cell. Each sector, and each task holding others, also gets its `drill`: the same tree under
    it laid out again on the whole circle, one place per task, for the page to draw when the operator drills into it
    (empty for a task holding none)."""
    for sector, polygon in zip(model["sectors"], tile(CIRCLE, [s["count"] for s in model["sectors"]]), strict=True):
        sector["polygon"], sector["drill"] = _rounded(polygon), _group(sector["roots"], CIRCLE)
        for cell, place in zip(_walk(sector["roots"]), _group(sector["roots"], polygon), strict=True):
            cell["polygon"], cell["own"] = place["polygon"], place["own"]
            cell["drill"] = _laid(cell, CIRCLE) if cell["children"] else []


def _walk(cells: list[dict[str, Any]]) -> Iterator[dict[str, Any]]:
    for cell in cells:
        yield cell
        yield from _walk(cell["children"])


def _group(cells: list[dict[str, Any]], parent: Polygon) -> list[dict[str, Any]]:
    pieces = tile(parent, [cell["count"] for cell in cells])
    return [place for cell, polygon in zip(cells, pieces, strict=True) for place in _laid(cell, polygon)]


def _laid(cell: dict[str, Any], polygon: Polygon) -> list[dict[str, Any]]:
    """`cell` and every cell under it laid out in `polygon`, a group before the cells inside it."""
    if not cell["children"]:
        return [{"id": cell["id"], "polygon": _rounded(polygon), "own": None}]
    own, *held = tile(polygon, [1, *(child["count"] for child in cell["children"])])
    inside = (place for child, piece in zip(cell["children"], held, strict=True) for place in _laid(child, piece))
    return [{"id": cell["id"], "polygon": _rounded(polygon), "own": _rounded(own)}, *inside]


def _rounded(polygon: Polygon) -> Polygon:
    return [(round(x, _PLACES), round(y, _PLACES)) for x, y in polygon]
