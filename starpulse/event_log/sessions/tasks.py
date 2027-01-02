"""The task each session was dispatched to: the board binds a session to a task as it publishes the dispatch, and the
session's spend bills to it. A session keeps its first binding, and one the board never dispatched has none. The row
also holds the session's newest dispatch, which is where a restart reads whether a task was ever dispatched to and
which dispatch its session has not ended.

A binding also says why its session started. A new session is bound by whichever hears it first, its dispatch or its own
first event, so whoever drives a start keeps the reason in the `state` bucket first, for the binding to take."""

import json
import logging
import time
from collections.abc import Collection, Iterable, Mapping, Sequence
from datetime import UTC, datetime
from functools import cache
from typing import Any, NamedTuple

import _starpulse_sessions
from pydantic import TypeAdapter
from sqlalchemy import ColumnElement, Connection, Engine, Select, and_, bindparam, case, exists, func, or_, select, text
from sqlalchemy.exc import SQLAlchemyError

from starpulse.contracts.sessions.harness import ADAPTERS, SessionId, holder_id
from starpulse.contracts.values.store_values import SessionState
from starpulse.event_log.database.pinned import connected
from starpulse.event_log.outbox.stream import Unavailable
from starpulse.event_log.readmodel import task_uuid
from starpulse.event_log.schema.tables import SESSION_LINKED, from_stored, session_profile_history, session_tasks
from starpulse.event_log.state import kept
from starpulse.event_log.state.bucket import Bucket
from starpulse.event_log.store import StoredEvent
from starpulse.event_log.writer.client import send
from starpulse.event_log.writer.writes import BindSession, ChangeProfile, MarkSession

__all__ = [
    "PAIRS_SIGNAL",
    "Ran",
    "Row",
    "bind",
    "bound",
    "change_profile",
    "continuation",
    "continued_by",
    "last_ran",
    "pairs_since",
    "row_of",
    "task_of_ref",
    "counts",
    "elsewhere",
    "links",
    "listed",
    "issued",
    "models",
    "named",
    "newest_dispatch",
    "nudged",
    "recorded",
    "released",
    "started",
    "taken",
    "unended_opened",
    "wakes",
    "waking",
    "waking_session",
    "woken",
]

logger = logging.getLogger(__name__)

_SESSION = TypeAdapter(SessionId)

_WAKING = "waking"


def waking(state: Bucket, task: str, reason: str | None) -> None:
    """Keep `reason` as why the next session bound to `task` starts, or with None drop the one kept, fail-open: a start
    never waits on it."""
    row = None if reason is None else {"reason": reason, "at": time.time()}
    try:
        kept.keep_entry(state, _WAKING, task, row)
    except Unavailable:
        logger.warning("why %s's session starts was not kept", task, exc_info=True)


def waking_session(engine: Engine, state: Bucket, harness: str, session: str, reason: str | None) -> None:
    """`waking` for the task `session` of `harness` is bound to; nothing for one bound to none, or a store that cannot
    be read."""
    try:
        with engine.connect() as db:
            task = bound(db, harness, session)[0]
    except SQLAlchemyError:
        logger.warning("why %s's task is woken was not kept", session, exc_info=True)
        return
    if task is not None:
        waking(state, task, reason)


def wakes(state: Bucket, task: str, within: float) -> str | None:
    """The reason kept for `task`'s start, which stays kept: None when none was kept in the last `within` seconds, the
    time a started session has to report, or it cannot be read."""
    try:
        row = kept.load(state, kept.key(_WAKING, task))
    except Unavailable:
        logger.warning("why %s's session started cannot be read", task, exc_info=True)
        return None
    return row["reason"] if row is not None and time.time() - row["at"] < within else None


def woken(state: Bucket, task: str, within: float) -> str | None:
    """Take the reason `wakes` answers, which is then no longer kept."""
    reason = wakes(state, task, within)
    try:
        kept.keep_entry(state, _WAKING, task, None)
    except Unavailable:
        logger.warning("why %s's session started is still kept", task, exc_info=True)
        return None
    return reason


def bind(
    engine: Engine,
    harness: str,
    session: str,
    task: str,
    at: float | None = None,
    dispatch: Mapping[str, Any] | None = None,
    reason: str | None = None,
    under: str | None = None,
    account: str | None = None,
    terminal: str | None = None,
    model: str | None = None,
    effort: str | None = None,
) -> None:
    """Bind `session` of `harness` to `task`, dispatched at `at` (now when None), unless it is bound already; the task's newest binding is its one live session. A blank `session` binds nothing; a `harness` with no adapter or a `session` that is no UUID raises ValueError.

    A `dispatch` (`{session, replaces, rebind}` as the dispatch event carries it) is also the session's newest one: a
    session bound to the task already takes it in place of its last. `reason` is why the session started: a session
    keeps the first one given. With `under`, the issued id of a bound session, `session` is the harness's own id for it
    and is only listed on that row. `terminal` is the adapter and handle a launch opened it through. `model` and
    `effort` are the pair a launch runs it on."""
    if not session:
        return
    newest = (
        {
            "dispatch_name": dispatch.get("session"),
            "replaces": dispatch.get("replaces"),
            "rebind": bool(dispatch.get("rebind")),
            "dispatched_on": at,
        }
        if dispatch is not None
        else {}
    )
    if harness not in ADAPTERS:
        raise ValueError(f"the harness {harness!r} has no adapter")
    session_id = _SESSION.validate_python(session)
    at = time.time() if at is None else at
    change = BindSession(
        harness=harness,
        session=session_id,
        task=task,
        at=at,
        reason=reason,
        dispatch=newest or None,
        under=under,
        account=account,
        terminal=terminal,
        model=model,
        effort=effort,
    )
    if send(engine.url.database, change) is not None:
        return
    with engine.begin() as db:
        _starpulse_sessions.bind(db, change.model_dump_json())


def change_profile(
    engine: Engine,
    harness: str,
    session: str,
    model: str | None,
    effort: str | None,
    reason: str,
    at: float | None = None,
    *,
    asked: bool = False,
    started: bool = False,
) -> str | None:
    """Note that `session` of `harness` runs on `model` and `effort` at `at` (now when None), a None field as it was:
    a change is appended to its history with `reason`. Answers the session's task when its pair changed, None for no
    change or a session with no row. With `started`, a start that reopens the session appends `reason` whatever the
    pair; with `asked`, a change a caller asked for is applied however old `at` is."""
    sighted = not (asked or started)  # a sight of the pair a row holds writes nothing, as a hook tells it on every call
    if sighted and ((row := row_of(engine, harness, session)) is None or _holds(row, model, effort)):
        return None
    change = ChangeProfile(
        harness=harness,
        session=session,
        model=model,
        effort=effort,
        reason=reason,
        at=time.time() if at is None else at,
        asked=asked,
        started=started,
    )
    if (answer := send(engine.url.database, change)) is not None:
        return answer["task"]
    with engine.begin() as db:
        return _starpulse_sessions.change(db, change.model_dump_json())


def recorded(db: Connection, appended: Iterable[StoredEvent]) -> None:
    """Record on the session rows each claim and release `appended`, Events just folded onto their Tasks, make, in `db`."""
    for event in appended:
        edited, released_claim = event.type == "FieldsEdited", event.type == "Released"
        fields = event.payload.get("changes") if edited else event.payload
        named = fields.get("assignee") if isinstance(fields, Mapping) else None
        session = "" if released_claim else named
        if isinstance(session, str) and (session or edited or released_claim):
            change = MarkSession(task=event.subject_id, nudged=None, claimed=session)
            _starpulse_sessions.mark(db, change.model_dump_json())
            if session and (other := elsewhere(db, event.subject_id, session)):
                logger.warning("%s is bound to %s, so %s's claim is on no row", session, other, event.subject_id)


def elsewhere(db: Connection, task: str, session: str) -> str | None:
    """The key of a task other than `task` whose row names `session`, which so takes no second task; None for none."""
    rows = (_row(db, harness, session) for harness in ADAPTERS)
    return next((row.task for row in rows if row is not None and row.task != task), None)


def nudged(engine: Engine, task: str, at: float) -> None:
    """Note that `task`'s live session was nudged at `at`."""
    _mark(engine, MarkSession(task=task, nudged=at))


def released(engine: Engine, task: str, holder: str = "") -> None:
    """End the row of `holder`, which `task` let go of; with none named, the row of a holder whose session had stopped."""
    _mark(engine, MarkSession(task=task, nudged=None, released=holder or None))


def taken(engine: Engine, task: str, session: str) -> None:
    """Make `session`'s row the live one of `task`, which accepted it as its holder; nothing for a session with no row."""
    _mark(engine, MarkSession(task=task, nudged=None, taken=session))


def _mark(engine: Engine, change: MarkSession) -> None:
    if send(engine.url.database, change) is not None:
        return
    with engine.begin() as db:
        _starpulse_sessions.mark(db, change.model_dump_json())


_ROW = select(
    task_uuid.key_of(session_tasks.c.task_id).label("task"),
    session_tasks.c.at,
    session_tasks.c.account,
    session_tasks.c.terminal,
    session_tasks.c.session.label("issued"),
).where(session_tasks.c.harness == bindparam("harness"))
_BOUND = _ROW.where(session_tasks.c.session == bindparam("session"))
#: The row that lists `session` as the harness's own id; only rows with a list are read, through their partial index.
_LISTED_UNDER = _ROW.where(
    session_tasks.c.harness_ids.is_not(None),
    text(f'EXISTS (SELECT 1 FROM json_each("{session_tasks.name}"."harness_ids") WHERE value = :session)'),
)

#: The id a row's conversation runs under when no dispatch made it the row's own: the newest the harness gave it, else
#: the id of a row no dispatch made.
_CONTINUES: ColumnElement[str] = func.coalesce(
    func.json_extract(session_tasks.c.harness_ids, "$[#-1]"),
    case((session_tasks.c.dispatched_on.is_(None), session_tasks.c.session)),
)


def task_of(engine: Engine, session: str) -> str | None:
    """The key of the task `session`'s row names, under any harness and any of its ids; None for one with no row."""
    with engine.connect() as db:
        return next(filter(None, (bound(db, harness, session)[0] for harness in ADAPTERS)), None)


def harness_bound(engine: Engine, session: str) -> str | None:
    """The harness of `session`'s row, under any of its ids; None for one with no row."""
    with engine.connect() as db:
        return next((str(harness) for harness in ADAPTERS if _row(db, harness, session)), None)


def bound(db: Connection, harness: str, session: str) -> tuple[str | None, float | None]:
    """The task `session` of `harness` is bound to and when it was bound: no task when the board never dispatched
    it, and no time when its binding kept none."""
    row = _row(db, harness, session)
    return (None, None) if row is None else (row.task, row.at and row.at.timestamp())


def _row(db: Connection, harness: str, session: str) -> Any:
    named = {"harness": harness, "session": session}
    return db.execute(_BOUND, named).first() or db.execute(_LISTED_UNDER, named).first()


def account_of(engine: Engine, harness: str, session: str) -> str:
    """The account `session` of `harness` runs on, under either of its ids; empty when its row names none."""
    with connected(engine) as db:
        row = _row(db, harness, session)
    return (row and row.account) or ""


def opened_by(engine: Engine, session: str) -> tuple[str, str, str] | None:
    """The harness, account and terminal of `session`'s row, under any of its ids, when a launch opened it through a
    terminal adapter; None for any other session."""
    with engine.connect() as db:
        for harness in ADAPTERS:
            if (row := _row(db, harness, session)) and row.account and row.terminal:
                return str(harness), row.account, row.terminal
    return None


_UNENDED_OPENED = select(session_tasks.c.session).where(
    session_tasks.c.harness == bindparam("harness"),
    session_tasks.c.terminal != "",
    session_tasks.c.ended_on.is_(None),
)


def unended_opened(engine: Engine, harness: str) -> list[str]:
    """Each session of `harness` a launch opened through a terminal adapter whose row tells no end, whatever its task's
    state: a finished task's session still runs until its terminal ends."""
    with engine.connect() as db:
        return list(db.execute(_UNENDED_OPENED, {"harness": harness}).scalars())


_WHOLE = select(
    task_uuid.key_of(session_tasks.c.task_id).label("task"),
    *(
        session_tasks.c[name]
        for name in (
            "session",
            "harness_ids",
            "state",
            "settled_on",
            "ended_on",
            "account",
            "terminal",
            "dispatched_on",
        )
    ),
).where(session_tasks.c.harness == bindparam("harness"), session_tasks.c.session == bindparam("session"))


def session_row(engine: Engine, session: str) -> tuple[str, Any] | None:
    """The harness and row of the session `session` names, under any of its ids; None for one with no row."""
    with engine.connect() as db:
        for harness in ADAPTERS:
            if found := _row(db, harness, session):
                return str(harness), db.execute(_WHOLE, {"harness": harness, "session": found.issued}).one()
    return None


_NAMED = select(*(session_tasks.c[name] for name in ("harness", "session", "harness_ids", "state", "account"))).where(
    session_tasks.c.harness.in_(bindparam("harnesses", expanding=True))
)
#: Two reads, each by an index: one `OR` of them scans every row ever kept.
_BOUND_AMONG = _NAMED.where(session_tasks.c.session.in_(bindparam("sessions", expanding=True)))
_LISTED = _NAMED.where(session_tasks.c.harness_ids.is_not(None))


def session_rows(engine: Engine, sessions: Collection[str]) -> dict[str, tuple[str, Any]]:
    """The harness and row (`state`, `account`) of each of `sessions` that has one, named by any of its ids: what
    `session_row` finds of each, in one read, as a pass over every registration asks of hundreds."""
    named = set(sessions)
    if not named:
        return {}
    with engine.connect() as db:
        harnesses = {"harnesses": list(ADAPTERS)}
        rows = [
            *db.execute(_BOUND_AMONG, {**harnesses, "sessions": list(named)}),
            *db.execute(_LISTED, harnesses),
        ]
    order = {str(harness): at for at, harness in enumerate(ADAPTERS)}
    found: dict[str, tuple[tuple[int, int], Any]] = {}  # the row `_row` would pick: by harness, its own id first
    for row in rows:
        for rank, ids in enumerate(((row.session,), row.harness_ids or ())):
            for each in named.intersection(ids):
                at = (order[row.harness], rank)
                if each not in found or at < found[each][0]:
                    found[each] = (at, row)
    return {session: (str(row.harness), row) for session, (_, row) in found.items()}


def ended_among(engine: Engine, sessions: Collection[str]) -> set[str]:
    """Those of `sessions`, each named by any of its ids, whose row tells its end."""
    return {session for session, (_, row) in session_rows(engine, sessions).items() if not is_open(row)}


def row_id(engine: Engine, session: str) -> str:
    """The id of the row of the session `session` names under any of its ids; `session` for one with no row."""
    found = session_row(engine, session)
    return found[1].session if found else session


def is_open(row: Any) -> bool:
    """Whether the session of `row` has told no end."""
    return row.state in (SessionState.WORKING, SessionState.SETTLED)


def end_of(engine: Engine, session: str) -> tuple[tuple[str, ...], datetime | None] | None:
    """Every id of the session `session` names, oldest first, while its row tells no end, else none; and when that row
    says it ended. None for a session with no row."""
    if (found := session_row(engine, session)) is None:
        return None
    row = found[1]
    return (row.session, *(row.harness_ids or ())) if is_open(row) else (), row.ended_on


def _of(task: str | ColumnElement) -> Any:
    return session_tasks.c.task_id == task_uuid.of(task)


#: Built once, as the Detail runs it on every read: building a statement and its cache key costs more than running it.
_LINKS = (
    select(*(session_tasks.c[name] for name in ("session", "harness", "at", "replaces", "model", "effort", "reason")))
    .where(_of(bindparam("task")))
    .order_by(session_tasks.c.at, session_tasks.c.id)
)


#: Built once, as `_LINKS` is: the Detail of a held working task reads it too.
_NEWEST_LINK = (
    select(_CONTINUES.label("session"))
    .where(_of(bindparam("task")))
    .order_by(text(f"{SESSION_LINKED.format(session_tasks.name)} DESC"), session_tasks.c.id.desc())
    .limit(1)
)


class Ran(NamedTuple):
    """The pair a task's newest session with one runs on, and whether that session is still open."""

    harness: str
    model: str
    effort: str | None
    live: bool


#: Built once, as `_NEWEST_LINK` is.
_NEWEST_PAIR = (
    select(session_tasks.c.harness, session_tasks.c.model, session_tasks.c.effort, session_tasks.c.state)
    .where(_of(bindparam("task")), session_tasks.c.model.is_not(None))
    .order_by(text(f"{SESSION_LINKED.format(session_tasks.name)} DESC"), session_tasks.c.id.desc())
    .limit(1)
)


def last_ran(engine: Engine, task: str) -> Ran | None:
    """The pair of `task`'s newest session that holds one; None when no session of it does."""
    with connected(engine) as db:
        row = db.execute(_NEWEST_PAIR, {"task": task}).first()
    return None if row is None else Ran(row.harness, row.model, row.effort, row.state != SessionState.ENDED)


class Row(NamedTuple):
    """A session's record: its UUID and the pair it holds, None for one not known."""

    id: str
    harness: str
    model: str | None
    effort: str | None


_PAIR = select(session_tasks.c.id, session_tasks.c.harness, session_tasks.c.model, session_tasks.c.effort).where(
    session_tasks.c.harness == bindparam("harness")
)
_PAIR_BOUND = _PAIR.where(session_tasks.c.session == bindparam("session"))
_PAIR_LISTED_UNDER = _PAIR.where(
    session_tasks.c.harness_ids.is_not(None),
    text(f'EXISTS (SELECT 1 FROM json_each("{session_tasks.name}"."harness_ids") WHERE value = :session)'),
)


def row_of(engine: Engine, harness: str, session: str) -> Row | None:
    """The record of `session` of `harness`, by the id it was issued or one it lists; None for a session with no row."""
    named = {"harness": harness, "session": session}
    with connected(engine) as db:
        row = db.execute(_PAIR_BOUND, named).first() or db.execute(_PAIR_LISTED_UNDER, named).first()
    return None if row is None else Row(*row)


def _holds(row: Row, model: str | None, effort: str | None) -> bool:
    """Whether a sight of `model` and `effort` leaves `row`'s pair as it is: each unseen, what it holds, or the family
    alias of the full id it holds."""
    if effort not in (None, row.effort):
        return False
    if model in (None, row.model):
        return True
    return bool(row.model and model and "-" not in model and _starpulse_sessions.same_model(model, row.model))


def task_of_ref(engine: Engine, ref: str) -> str | None:
    """The key of the task of the session `ref` names, its record's UUID or the id it was issued; None for none."""
    c = session_tasks.c
    task = task_uuid.key_of(c.task_id)
    with connected(engine) as db:
        if found := db.scalar(select(task).where(c.id == ref)):
            return found
        return db.scalar(select(task).where(c.harness.in_(ADAPTERS), c.session == ref).limit(1))


#: What moves when a row's pair changes, which the session stream is woken by.
PAIRS_SIGNAL = f"SELECT coalesce(max(profile_seq), 0) FROM {session_tasks.name}"


def pairs_since(engine: Engine, since: int) -> tuple[int, set[str]]:
    """The newest change of any row's pair, and the key of each task one of whose rows changed its pair after `since`."""
    c = session_tasks.c
    with connected(engine) as db:
        latest = db.scalar(select(func.coalesce(func.max(c.profile_seq), 0)))
        changed = select(task_uuid.key_of(c.task_id)).where(c.profile_seq > since)
        return latest or 0, set(db.scalars(changed))


def continuation(engine: Engine, task: str) -> str:
    """The id a branch or resume gave the holder's conversation: the newest the harness gave the session of `task`'s
    newest link, else that session when no dispatch made the link. Empty otherwise, or when none is linked."""
    with connected(engine) as db:
        row = db.execute(_NEWEST_LINK, {"task": task}).first()
    return (row and row.session) or ""


def continued_by(engine: Engine, session: str) -> set[str]:
    """Each task whose `continuation` is `session`."""
    c, later = session_tasks.c, session_tasks.alias("later")
    newer = text(f"{SESSION_LINKED.format('later')} > {SESSION_LINKED.format(session_tasks.name)}")
    superseded = exists().select_from(later).where(later.c.task_id == c.task_id, newer)
    found = select(task_uuid.key_of(c.task_id)).where(_CONTINUES.in_([session]), ~superseded)
    with engine.connect() as db:
        return set(db.scalars(found))


def started(engine: Engine, task: str) -> bool:
    """Whether a session was ever dispatched to `task`."""
    found = select(session_tasks.c.session).where(_of(task), session_tasks.c.dispatched_on.is_not(None)).limit(1)
    with engine.connect() as db:
        return db.execute(found).first() is not None


#: One statement answering one row: SQLite gives up Python's interpreter lock at each row it steps.
_COUNTS = (
    "SELECT json_group_object(task, bound) FROM (SELECT asked.value AS task, count(*) AS bound "
    f"FROM json_each(:tasks) AS asked CROSS JOIN {session_tasks.name} AS held "
    f"ON held.task_id = {task_uuid.stored_sql('asked.value')} GROUP BY asked.value)"
)


def counts(engine: Engine, tasks: Collection[str]) -> dict[str, int]:
    """How many sessions are bound to each of `tasks`, read in one statement."""
    found = dict.fromkeys(tasks, 0)
    with engine.connect() as db:
        held = db.exec_driver_sql(_COUNTS, {"tasks": json.dumps(list(found))}).scalar_one()
    return found | json.loads(held)


def models(engine: Engine, since: float) -> list[str]:
    """Each model the main work of a session bound since `since` ran on."""
    c = session_tasks.c
    with engine.connect() as db:
        return list(db.scalars(select(c.model).where(c.at >= since, c.model != "").distinct()))


def links(engine: Engine, task: str) -> list[dict[str, Any]]:
    """`{session, harness, boundAt, replaces, model, effort, reason}` of each session bound to `task`, oldest binding
    first; `replaces` is None for a holder with no session id, `model` and `effort` for a session whose telemetry gave
    none, `reason` for one the board drove no start of."""
    with connected(engine) as db:
        return [
            {
                "session": row.session,
                "harness": row.harness,
                "boundAt": row.at,
                "replaces": holder_id(row.replaces),
                "model": row.model,
                "effort": row.effort,
                "reason": row.reason,
            }
            for row in db.execute(_LINKS, {"task": task})
            if holder_id(row.session)  # a holder recorded by name is no session
        ]


def links_of(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """The `{id, session, harness, boundOn, replaces, model, effort, reason}` of each of one task's stored binding
    `rows` but a holder recorded by name, which is no session; `replaces` is the row UUID of the session it replaced."""
    # a session replaces one bound to the same task, which is named only if this answers it
    ids = {row["session"]: row["id"] for row in rows if holder_id(row["session"])}
    return [
        {
            "id": row["id"],
            "session": row["session"],
            "harness": row["harness"],
            "boundOn": from_stored(row["at"]),
            "replaces": ids.get(row["replaces"]),
            "model": row["model"],
            "effort": row["effort"],
            "reason": row["reason"],
        }
        for row in rows
        if holder_id(row["session"])
    ]


class Listed(NamedTuple):
    """A session as `listed` answers it, its fields in the order the read selects them."""

    harness: str
    session: str
    runs: str
    uuid: str
    key: str
    state: str
    settled_on: datetime | None
    ended_on: datetime | None
    account: str | None
    terminal: str | None
    bound_on: datetime | None
    id: str
    replaces: str | None = None
    dispatched_on: datetime | None = None
    model: str | None = None
    effort: str | None = None
    reason: str | None = None
    #: Both empty unless the read was asked for them: each change of the pair, oldest first, and the kind, size and
    #: criterion texts of the task, which its default pair is read from.
    changes: tuple[dict[str, Any], ...] = ()
    sizing: list[Any] | None = None


def _changes_of() -> ColumnElement[str]:
    p = session_profile_history.c
    change = func.json_array(p.previous_model, p.previous_effort, p.model, p.effort, p.at, p.reason, p.id)
    of_row = p.session_id == session_tasks.c.id
    return select(func.json_group_array(change).aggregate_order_by(p.at, p.id)).where(of_row).scalar_subquery()


def _if_paired(read: ColumnElement[str]) -> ColumnElement[str]:
    return func.json(case((session_tasks.c.model.is_not(None), read)))


def _changes(stored: list[list[Any]] | None) -> tuple[dict[str, Any], ...]:
    names = ("previousModel", "previousEffort", "model", "effort", "changedOn", "reason", "id")
    return tuple(dict(zip(names, [*row[:4], _stamp(row[4]), *row[5:]], strict=True)) for row in stored or ())


def _stamp(stored: str | None) -> datetime | None:
    """A `UtcDateTime` column read as the text it is stored as."""
    return None if stored is None else datetime.fromisoformat(stored).replace(tzinfo=UTC)


def _packed(detailed: bool) -> Select[str]:
    """`Listed`'s columns of every session as one row: each row stepped gives up the interpreter lock and waits for it
    again."""
    c = session_tasks.c
    values = func.json_array(
        c.harness,
        c.session,
        func.coalesce(func.json_extract(c.harness_ids, "$[#-1]"), c.session),
        c.task_id,
        task_uuid.key_of(c.task_id),
        c.state,
        c.settled_on,
        c.ended_on,
        c.account,
        c.terminal,
        c.at,
        c.id,
        c.replaces,
        c.dispatched_on,
        c.model,
        c.effort,
        c.reason,
        # a session of no known pair has no change and none to measure its default against
        *(map(_if_paired, (_changes_of(), task_uuid.sizing_of(c.task_id))) if detailed else ()),
    )
    return select(func.json_group_array(values).aggregate_order_by(c.at, c.id))


#: Built once for each shape, as `_LINKS` is: building a statement and its cache key costs more than running it.
@cache
def _listing(of_task: bool, detailed: bool) -> Select[str]:
    c = session_tasks.c
    bound_to = _of(bindparam("task")) if of_task else c.task_id.in_(task_uuid.open_tasks())
    return _packed(detailed).where(bound_to)


def listed(engine: Engine, task: str | None, *where: ColumnElement[bool], detailed: bool = False) -> list[Listed]:
    """The `harness`, `session`, the id the harness now `runs` it under, task (`uuid`, `key`), `state`, `settled_on`,
    `ended_on`, `account`, `terminal`, `bound_on`, row `id`, `replaces`, `dispatched_on`, `model`, `effort` and `reason`
    of each session bound to `task`, or with none to any open task, oldest binding first; `where` narrows them, and
    `detailed` adds each one's `changes` and `sizing`."""
    packed = _listing(task is not None, detailed)
    if where:
        packed = packed.where(*where)
    return _read_listed(engine, packed, {} if task is None else {"task": task}, detailed)


def named(engine: Engine, ids: Collection[str], sessions: Collection[str]) -> list[Listed]:
    """`listed`'s detailed fields of each session whose row's UUID is one of `ids`, or that its harness calls one of
    `sessions` now, whatever its task's state."""
    c = session_tasks.c
    # the harness leads each term, so the (harness, session) index and the `harness_ids` one answer them
    known = c.harness.in_(list(ADAPTERS))
    runs = func.json_extract(c.harness_ids, "$[#-1]")
    packed = _packed(True).where(
        or_(
            c.id.in_(ids),
            and_(known, c.session.in_(sessions)),
            and_(known, c.harness_ids.is_not(None), runs.in_(sessions)),
        )
    )
    return _read_listed(engine, packed, {}, True)


def issued(engine: Engine, row: str) -> str | None:
    """The id the session of row `row` is listed under; None for no such row."""
    with engine.connect() as db:
        return db.scalar(select(session_tasks.c.session).where(session_tasks.c.id == row))


def _read_listed(engine: Engine, packed: Select[str], params: Mapping[str, str], detailed: bool) -> list[Listed]:
    with engine.connect() as db:
        rows = json.loads(db.execute(packed, params).scalar_one())
    for row in rows:
        for time_at in (6, 7, 10, 13):  # the columns `Listed` holds as times
            row[time_at] = _stamp(row[time_at])
        if detailed:
            row[17] = _changes(row[17])
    return [Listed(*row) for row in rows]


def unended(engine: Engine, *, claimed: bool = False) -> dict[str, Listed]:
    """Each open task's session that has not ended, by the task's key; with `claimed`, only its holder's."""
    c = session_tasks.c
    # both: a row ended with no recorded end has no `ended_on`
    where = [c.state != SessionState.ENDED, c.ended_on.is_(None), *([c.claimed_on.is_not(None)] if claimed else [])]
    return {row.key: row for row in listed(engine, None, *where)}


def newest_dispatch(engine: Engine, task: str, until: float, since: float) -> dict[str, Any] | None:
    """`{session, replaces, rebind, at}` of the newest dispatch to `task` after `since` and up to `until`, else None."""
    c = session_tasks.c
    found = (
        select(c.dispatch_name, c.replaces, c.rebind, c.dispatched_on)
        .where(_of(task), c.dispatched_on <= until, c.dispatched_on > since)
        .order_by(c.dispatched_on.desc())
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
        "at": row.dispatched_on.timestamp(),
    }
