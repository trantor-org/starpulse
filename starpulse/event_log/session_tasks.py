"""The task each session was dispatched to: the board binds a session to a task as it publishes the dispatch, and the
session's spend bills to it. A session keeps its first binding, and one the board never dispatched has none. The row
also holds the session's newest dispatch, which is where a restart reads whether a task was ever dispatched to and
which dispatch its session has not ended."""

import time
from collections.abc import Mapping, Sequence
from typing import Any

from pydantic import TypeAdapter
from sqlalchemy import Connection, Engine, select, update
from sqlalchemy.dialects import sqlite

from starpulse.contracts.harness import Harness, SessionId, holder_id
from starpulse.event_log.readmodel import task_uuid
from starpulse.event_log.tables import session_tasks

__all__ = ["bind", "bound", "links", "listed", "newest_dispatch", "ran", "started"]

_SESSION = TypeAdapter(SessionId)


def bind(
    engine: Engine,
    harness: str,
    session: str,
    task: str,
    at: float | None = None,
    dispatch: Mapping[str, Any] | None = None,
) -> None:
    """Bind `session` of `harness` to `task`, dispatched at `at` (now when None), unless it is bound already. A blank `session` binds nothing; a `harness` outside the enum or a `session` that is no UUID raises ValueError.

    A `dispatch` (`{session, replaces, rebind}` as the dispatch event carries it) is also the session's newest one: a
    session bound to the task already takes it in place of its last."""
    if not session:
        return
    newest = (
        {
            "dispatch_name": dispatch.get("session"),
            "replaces": dispatch.get("replaces"),
            "rebind": bool(dispatch.get("rebind")),
            "dispatched_at": at,
        }
        if dispatch is not None
        else {}
    )
    at = time.time() if at is None else at
    stored = task_uuid.of(task)
    insert = sqlite.insert(session_tasks).values(
        harness=Harness(harness).value,
        session=_SESSION.validate_python(session),
        task_id=stored,
        at=at,
        **newest,
    )
    with engine.begin() as db:
        db.execute(
            insert.on_conflict_do_update(
                index_elements=["harness", "session"], set_=newest, where=session_tasks.c.task_id == stored
            )
            if newest
            else insert.on_conflict_do_nothing()
        )


def bound(db: Connection, harness: str, session: str) -> tuple[str | None, float | None]:
    """The task `session` of `harness` is bound to and when it was bound: no task when the board never dispatched
    it, and no time when its binding kept none."""
    row = db.execute(
        select(task_uuid.key_of(session_tasks.c.task_id).label("task"), session_tasks.c.at).where(
            session_tasks.c.harness == harness, session_tasks.c.session == session
        )
    ).first()
    return (None, None) if row is None else (row.task, row.at and row.at.timestamp())


def ran(db: Connection, harness: str, session: str, model: str, effort: str | None) -> None:
    """Keep `model` and `effort`, the pair that did most of the main-thread work of `session` of `harness`, on its
    binding."""
    c = session_tasks.c
    db.execute(
        update(session_tasks).where(c.harness == harness, c.session == session).values(model=model, effort=effort)
    )


def _of(task: str) -> Any:
    return session_tasks.c.task_id == task_uuid.of(task)


def started(engine: Engine, task: str) -> bool:
    """Whether a session was ever dispatched to `task`."""
    found = select(session_tasks.c.session).where(_of(task), session_tasks.c.dispatched_at.is_not(None)).limit(1)
    with engine.connect() as db:
        return db.execute(found).first() is not None


def links(engine: Engine, task: str) -> list[dict[str, Any]]:
    """`{session, harness, boundAt, replaces, model, effort}` of each session bound to `task`, oldest binding first;
    `replaces` is None for a holder with no session id, `model` and `effort` for a session whose telemetry gave none."""
    c = session_tasks.c
    found = select(c.session, c.harness, c.at, c.replaces, c.model, c.effort).where(_of(task)).order_by(c.at, c.id)
    with engine.connect() as db:
        return [
            {
                "session": row.session,
                "harness": row.harness,
                "boundAt": row.at,
                "replaces": holder_id(row.replaces),
                "model": row.model,
                "effort": row.effort,
            }
            for row in db.execute(found)
        ]


def listed(engine: Engine, task: str | None) -> Sequence[Any]:
    """The `harness`, `session` and task (`uuid`, `key`) of each session bound to `task`, or with none to any task not
    archived, oldest binding first."""
    c = session_tasks.c
    bound_to = _of(task) if task is not None else c.task_id.in_(task_uuid.open_tasks())
    found = select(c.harness, c.session, c.task_id.label("uuid"), task_uuid.key_of(c.task_id).label("key"))
    with engine.connect() as db:
        return db.execute(found.where(bound_to).order_by(c.at, c.id)).all()


def newest_dispatch(engine: Engine, task: str, until: float, since: float) -> dict[str, Any] | None:
    """`{session, replaces, rebind, at}` of the newest dispatch to `task` after `since` and up to `until`, else None."""
    c = session_tasks.c
    found = (
        select(c.dispatch_name, c.replaces, c.rebind, c.dispatched_at)
        .where(_of(task), c.dispatched_at <= until, c.dispatched_at > since)
        .order_by(c.dispatched_at.desc())
        .limit(1)
    )
    with engine.connect() as db:
        row = db.execute(found).first()
    if row is None:
        return None
    return {
        "session": row.dispatch_name or "",
        **({"replaces": row.replaces} if row.replaces else {}),
        **({"rebind": True} if row.rebind else {}),
        "at": row.dispatched_at.timestamp(),
    }
