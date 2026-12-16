"""The Clusters layout: the circular Voronoi treemap of the Clusters View model, on the unit circle.

Each group of cells is a power diagram of the polygon that holds it, one cell per node, each area following its task
count; a cell of a diagram in a convex polygon is convex, so every group tiles its parent exactly. The diagram is
StarPulse's Rust extension's `tile` (`starpulse/rust`): this module walks the tree and calls it once per group. It
seeds and iterates deterministically, so the same tree yields the same polygons."""

import math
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
    """Give every sector and cell of the Clusters `model` its `polygon`: the sectors tile the circle, a sector's roots
    tile the sector and a cell's children tile the cell, each by its task `count`."""
    _fill(model["sectors"], CIRCLE)


def _fill(nodes: list[dict[str, Any]], parent: Polygon) -> None:
    if not nodes:
        return
    for node, polygon in zip(nodes, tile(parent, [node["count"] for node in nodes]), strict=True):
        node["polygon"] = [(round(x, _PLACES), round(y, _PLACES)) for x, y in polygon]
        _fill(node.get("roots") or node["children"], polygon)
