"""The task each session was dispatched to: the board binds a session to a task as it publishes the dispatch, and the
session's spend bills to it. A session keeps its first binding, and one the board never dispatched has none."""

from sqlalchemy import Connection, Engine, select
from sqlalchemy.dialects import sqlite

from starpulse.event_log.tables import session_tasks

__all__ = ["bind", "bound"]


def bind(engine: Engine, harness: str, session: str, task: str, at: float | None = None) -> None:
    """Bind `session` of `harness` to `task`, dispatched at `at`, unless it is bound already. A blank `session` binds nothing."""
    if not session:
        return
    with engine.begin() as db:
        db.execute(
            sqlite.insert(session_tasks)
            .values(harness=harness, session=session, task=task, at=at)
            .on_conflict_do_nothing()
        )


def bound(db: Connection, harness: str, session: str) -> tuple[str | None, float | None]:
    """The task `session` of `harness` is bound to and when it was dispatched: no task when the board never dispatched
    it, and no time when its binding kept none."""
    row = db.execute(
        select(session_tasks.c.task, session_tasks.c.at).where(
            session_tasks.c.harness == harness, session_tasks.c.session == session
        )
    ).first()
    return (None, None) if row is None else (row.task, row.at)
