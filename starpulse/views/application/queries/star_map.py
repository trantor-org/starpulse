"""`GET /api/v1/starMap`: what the Star Map's first draw shows, read in one answer."""

from collections.abc import Callable, Mapping
from dataclasses import replace
from typing import Any

from pydantic_core import to_json

from starpulse.board.model.board_feed import BoardFeed
from starpulse.board.model.feed.summaries import STAR_MAP_ARCHIVED, STAR_MAP_OPEN
from starpulse.event_log.readmodel.hot_sql import Selection
from starpulse.views.model.board_layout import shapes_drawn
from starpulse.views.model.machine_shape import BOARD

#: How far back an ended task off the board is still on the map.
_ENDED_FOR_S = 86_400.0


def drawn_machines(records: Mapping[str, Mapping[str, Any]], canvas: float) -> frozenset[float]:
    """The shapes of the Board's layouts in `records` a canvas of shape `canvas` may draw."""
    levels = (records.get(BOARD, {}).get("geometry") or {}).get("levels") or ()
    return frozenset(shapes_drawn([level["shape"] for level in levels], canvas))


def machines_of(records: Mapping[str, Mapping[str, Any]], shapes: frozenset[float]) -> bytes:
    """`records`' machines as one JSON array's items: the Board's with the layouts of `shapes` alone, any other's with no
    layout, which the map's own level does not draw."""
    found = []
    for name, record in records.items():
        if levels := (geometry := record.get("geometry") or {}).get("levels"):
            kept = [level for level in levels if level["shape"] in shapes] if name == BOARD else []
            record = {**record, "geometry": {**geometry, "levels": kept}}
        found.append(to_json(record))
    return b",".join(found)


def star_map(
    feed: BoardFeed,
    position: Callable[[], int],
    now: float,
    task_prefix: str,
    machines: Callable[[], bytes],
) -> bytes:
    """A `StarMapV1`, encoded as it is read; `machines` answers the items of its `machines`."""
    at = position()  # before the reads: a change after it is replayed, none is missed
    drawn = [name for name in feed.machines if name != BOARD]
    on_board = Selection(drawn_since=feed.done_since(now))
    ended = replace(on_board, ended_since=now - _ENDED_FOR_S, by_archival=True)
    with feed.pinned_rows():
        return (
            b'{"position":%d,"taskPrefix":%s,"roles":%s,"tasks":[%s],"archivedTasks":[%s],"rows":%s,"machines":[%s]}'
            % (
                at,
                to_json(task_prefix),
                to_json(feed.roles.wire()),
                feed.map_tasks(on_board, STAR_MAP_OPEN),
                feed.map_tasks(ended, STAR_MAP_ARCHIVED),
                feed.open_map_rows(drawn),
                machines(),
            )
        )
