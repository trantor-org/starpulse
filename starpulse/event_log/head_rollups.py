"""The rollup the `pr-checks` events last published for a pull request, read back from what the log and history keep."""

from collections.abc import Mapping
from typing import Any

from sqlalchemy import Engine, select

from starpulse.event_log.readmodel import task_uuid
from starpulse.event_log.tables import events, latest_events

__all__ = ["last_rollup"]

_ROLLUPS = ("ROLLUP_PASSED", "ROLLUP_FAILING", "ROLLUP_PENDING")


def last_rollup(engine: Engine, task: str, repository: str, number: int) -> Mapping[str, Any] | None:
    """The data of the newest rollup event of `task` when it names the pull request, else None: history keeps one per
    task and rollup state, so after another pull request replaced a row, an older one left for this one may be stale."""
    query = (
        select(events.c.fields)
        .join_from(latest_events, events, events.c.event_id == latest_events.c.event_id)
        .where(
            latest_events.c.task_uuid == task_uuid.of(task),
            latest_events.c.machine == "pr-checks",
            latest_events.c.event.in_(_ROLLUPS),
        )
        .order_by(latest_events.c.occurred_at.desc(), latest_events.c.id.desc())
        .limit(1)
    )
    with engine.connect() as db:
        data = (db.execute(query).scalar() or {}).get("data") or {}
    return data if (data.get("repository"), data.get("pr")) == (repository, number) else None
