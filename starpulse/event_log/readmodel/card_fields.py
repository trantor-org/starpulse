"""A card's pull requests, restated onto its `tasks` row so a list reads them with no resolver pass. No write moves
them, so restating them moves `seq` itself."""

from collections.abc import Mapping
from typing import Any

from sqlalchemy import Connection, bindparam, func, select, update

from starpulse.event_log.readmodel.tables import tasks

#: The `tasks` columns a fold neither reads nor writes: derived.
STORED = ("prs",)


def store_prs(db: Connection, prs: Mapping[str, list[dict[str, Any]]]) -> None:
    """Set the pull requests each task's row holds: its card's scalar fields, as the store holds them when it is told.
    Each row moves to the next `seq`, which the followers of the rows publish it from."""
    if prs:
        newest = tasks.alias()
        after = select(func.max(newest.c.seq) + 1).scalar_subquery()
        db.execute(
            update(tasks).where(tasks.c.id == bindparam("task")).values(prs=bindparam("b_prs"), seq=after),
            [{"task": task, "b_prs": found} for task, found in prs.items()],
        )
