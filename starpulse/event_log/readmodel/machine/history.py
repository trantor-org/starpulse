"""What happened in the machines, newest first: a page of the recorded events and of where each session is now.

An event is a `machine_events` row. A machine of `STATE_ONLY_MACHINES` records none, so a thing on it has one entry, the
newest step its `machine_tasks` row keeps. Both are read past one place and joined in one order.
"""

import json
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, NamedTuple

from sqlalchemy import Connection

from starpulse.contracts.requests.filters import Term
from starpulse.contracts.tasks.keys import reply_key_parts
from starpulse.event_log.readmodel.tables import NEWEST_AT, NEWEST_EVENT, lane_of
from starpulse.event_log.schema.tables import BOARD_MACHINE, STATE_ONLY_MACHINES, micros_sql, stored

__all__ = ["EPOCH", "Kept", "Place", "page"]

EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
#: A session's entry has no `seq`: this one, past every event's, puts it before an event of the same microsecond.
_SESSION_SEQ = 2**62


class Place(NamedTuple):
    """An entry's place in the order, which runs from the greatest down: its time in microseconds since the epoch, its
    event's `seq`, and a session's row."""

    at: int
    seq: int
    row: str


@dataclass(frozen=True)
class Kept:
    """What a read keeps: the entries on `machines`, of the things `subjects` names (a task's id, a run's own; None for
    every one), from `since` and before `until` (microseconds since the epoch), that meet every group of `terms`, all of one field, by any
    one of its terms, only the newest of each thing in its machine when `latest`. `finals` is the machines' final states, as `(machine,
    state)`."""

    machines: Collection[str]
    subjects: Collection[str] | None
    terms: Sequence[Sequence[Term]]
    latest: bool
    finals: Collection[tuple[str, str]]
    since: int = 0
    until: int = 2**52

    @property
    def timed(self) -> bool:
        return (self.since, self.until) != (Kept.since, Kept.until)


_MACHINES = 'json_each(:machines) AS wanted CROSS JOIN machines AS m ON m."name" = wanted.value'
_FINALS = (
    "SELECT s.id FROM json_each(:finals) AS f JOIN machines AS fm ON fm.name = f.value ->> 0 "
    "JOIN machine_states AS s ON s.machine_id = fm.id AND s.key = f.value ->> 1"
)
_IN_TIME = "e.occurred_on >= :since_on AND e.occurred_on < :until_on"
#: No later event of the same thing in the same machine: `e` is where the thing is now. Each index is named, or SQLite
#: reads every later event of the machine.
_NEWEST = " AND ".join(
    f"({unless}NOT EXISTS (SELECT 1 FROM machine_events AS later INDEXED BY ix_machine_events_{subject} "
    f"WHERE later.{subject} = e.{subject} AND later.machine_id = e.machine_id "
    "AND (later.occurred_on, later.seq) > (e.occurred_on, e.seq)))"
    for subject, unless in (("task_id", ""), ("run", "e.task_id IS NOT NULL OR "))
)
_NEWEST_FIRST = "ORDER BY e.occurred_on DESC, e.seq DESC LIMIT :limit"
#: The events of every thing on the machine `m`, by the index that holds all a filter reads.
_OF_MACHINE = f"FROM machine_events AS e INDEXED BY ix_machine_events_machine WHERE e.machine_id = m.id AND {_IN_TIME} AND {{kept}}"
_COUNT_THEN = f"SELECT sum((SELECT count(*) {_OF_MACHINE})) FROM {_MACHINES}".format(kept="1")
#: The same count for all time, by the index that holds the least of each event.
_COUNT_EVERY = (
    "SELECT sum((SELECT count(*) FROM machine_events AS e INDEXED BY ix_machine_events_every WHERE e.machine_id = m.id)) "
    f"FROM {_MACHINES}"
)
#: Each machine's newest by its index, then the newest of those.
_PICK_EVERY = (
    f"SELECT e.seq FROM {_MACHINES} CROSS JOIN machine_events AS e "
    f"ON e.seq IN (SELECT seq FROM (SELECT e.occurred_on, e.seq {_OF_MACHINE} {_NEWEST_FIRST})) {_NEWEST_FIRST}"
)
_EVERY = (
    f"FROM {_MACHINES} CROSS JOIN machine_events AS e INDEXED BY ix_machine_events_machine ON e.machine_id = m.id "
    f"WHERE {_IN_TIME} AND {{kept}}"
)
#: Those that left a thing in one of the states `{states}` keeps, sought by each.
_OF_STATES = (
    f"FROM {_MACHINES} CROSS JOIN machine_states AS s ON s.machine_id = m.id AND {{states}} CROSS JOIN machine_events AS e "
    f"INDEXED BY ix_machine_events_state ON e.machine_id = m.id AND e.state_id = s.id WHERE {_IN_TIME} AND {{kept}}"
)
#: Those of the events named, sought by each.
_OF_EVENTS = (
    f"FROM {_MACHINES} CROSS JOIN json_each(:events) AS named CROSS JOIN machine_events AS e "
    f"INDEXED BY ix_machine_events_event ON e.machine_id = m.id AND e.event = named.value WHERE {_IN_TIME} AND {{kept}}"
)
#: Each of those states' newest, then the newest of them all.
_PICK_STATES = (
    f"SELECT e.seq FROM {_MACHINES} CROSS JOIN machine_states AS s ON s.machine_id = m.id AND {{states}} "
    "CROSS JOIN machine_events AS e ON e.seq IN (SELECT seq FROM (SELECT e.occurred_on, e.seq FROM machine_events AS e "
    f"INDEXED BY ix_machine_events_state WHERE e.machine_id = m.id AND e.state_id = s.id AND {_IN_TIME} AND {{kept}} "
    f"{_NEWEST_FIRST})) {_NEWEST_FIRST}"
)
#: The latest time that some final state alone holds two pages of things since, by the rows that say where each is now.
_REACH = (
    "SELECT max((SELECT mt.active_on FROM machine_tasks AS mt INDEXED BY ix_machine_tasks_machine_state "
    "WHERE mt.machine_id = m.id AND mt.state_id = s.id AND mt.active_on >= :since_on AND mt.active_on < :until_on "
    "AND mt.active_on <= :before_on ORDER BY mt.active_on DESC LIMIT 1 OFFSET 2 * :limit)) "
    f"FROM {_MACHINES} CROSS JOIN machine_states AS s ON s.machine_id = m.id AND s.id IN ({_FINALS})"
)
#: The events of the things named, reached from their names.
_NAMED = (
    "FROM (SELECT e.* FROM json_each(:subjects) AS named CROSS JOIN machine_events AS e ON e.task_id = named.value "
    "UNION ALL SELECT e.* FROM json_each(:subjects) AS named CROSS JOIN machine_events AS e ON e.run = named.value "
    f"AND e.task_id IS NULL) AS e WHERE e.machine_id IN (SELECT m.id FROM {_MACHINES}) AND {_IN_TIME} AND {{kept}}"
)
#: How many things have an event in a machine then, and by `{ended}` none after.
_COUNT_THINGS_THEN = (
    "SELECT count(*) FROM (SELECT DISTINCT e.task_id, iif(e.task_id IS NULL, e.run, NULL) AS run "
    f"FROM {_MACHINES} CROSS JOIN machine_events AS e INDEXED BY ix_machine_events_machine ON e.machine_id = m.id "
    f"WHERE {_IN_TIME}) AS e WHERE {{ended}}"
)
#: No event of the thing after the time read, sought once a thing.
_ENDED = " AND ".join(
    f"NOT EXISTS (SELECT 1 FROM machine_events AS later INDEXED BY ix_machine_events_{subject} WHERE "
    f"later.{subject} = e.{subject} AND later.machine_id = (SELECT m.id FROM {_MACHINES}) AND later.occurred_on >= :until_on)"
    for subject in ("task_id", "run")
)
#: About how many things have an event in several machines, by the rows that hold where each is now: a task's lane is
#: on its own row, and any other thing's state on its `machine_tasks` row. A row from before its machine's first event is
#: of a thing that ended before the machine kept a history, so it has no entry.
_ESTIMATE = (
    f"SELECT (SELECT count(*) FROM {_MACHINES} CROSS JOIN {{states}}machine_tasks AS mt INDEXED BY "
    "ix_machine_tasks_machine_{index} ON mt.machine_id = m.id{sought} WHERE "
    f"m.name <> '{BOARD_MACHINE}' AND "
    "mt.active_on >= "
    "(SELECT min(began.occurred_on) FROM machine_events AS began WHERE began.machine_id = m.id) AND {placed}) + "
    f"(SELECT count(*) FROM {_MACHINES} CROSS JOIN tasks AS t INDEXED BY ix_tasks_entered "
    f"WHERE m.name = '{BOARD_MACHINE}' AND {{laned}})"
)
_STATE_BEFORE = (
    "SELECT s.key FROM machine_events AS b INDEXED BY ix_machine_events_{subject} CROSS JOIN machine_states AS s "
    "ON s.id = b.state_id WHERE b.{subject} = e.{subject} AND b.machine_id = e.machine_id "
    "AND (b.occurred_on, b.seq) < (e.occurred_on, e.seq) ORDER BY b.occurred_on DESC, b.seq DESC LIMIT 1"
)
#: Who sent the event. The Board's entry of a task's creation keeps the writer's role, so its creator is the task's own.
_BY = f"iif(m.name = '{BOARD_MACHINE}' AND e.occurred_on = t.created_on, coalesce(t.created_by, e.actor), e.actor)"
_EVENT_ENTRIES = (
    f"SELECT json_group_array(json_array({micros_sql('e.occurred_on')}, e.seq, e.id, m.name, "
    f"coalesce(t.key, e.task_id, e.run), t.id, iif(e.task_id IS NULL, ({_STATE_BEFORE.format(subject='run')}), "
    f"({_STATE_BEFORE.format(subject='task_id')})), s.key, e.event, {_BY}, {_NEWEST})) "
    "FROM ({picked}) AS picked CROSS JOIN machine_events AS e ON e.seq = picked.seq "
    "JOIN machines AS m ON m.id = e.machine_id LEFT JOIN machine_states AS s ON s.id = e.state_id "
    "LEFT JOIN tasks AS t ON t.id = e.task_id"
)

#: The rows `{kept}` keeps of every session, by the index of where each is now.
_EVERY_ROW = (
    f"FROM {_MACHINES} CROSS JOIN machine_tasks AS mt INDEXED BY ix_machine_tasks_newest_step ON mt.machine_id = m.id "
    f"WHERE {NEWEST_AT} >= :since AND {NEWEST_AT} < :until AND {{kept}}"
)
_NAMED_ROWS = (
    f"FROM {_MACHINES} CROSS JOIN machine_tasks AS mt ON mt.id IN (SELECT held.id FROM json_each(:subjects) AS named "
    "CROSS JOIN machine_tasks AS held ON (held.machine_id = m.id AND held.task_id = named.value) "
    "OR (held.machine_id = m.id AND held.run = named.value)) "
    f"WHERE {NEWEST_AT} >= :since AND {NEWEST_AT} < :until AND {{kept}}"
)
_SESSION_ENTRIES = (
    "SELECT json_group_array(json_array(picked.at, mt.id, mt.id, m.name, coalesce(t.key, mt.task_id, mt.run), t.id, "
    "iif(json_array_length(mt.trail) > 1, mt.trail ->> '$[#-2].state', NULL), s.key, mt.trail ->> '$[#-1].event')) "
    f"FROM (SELECT {NEWEST_AT} AS at, mt.id {{rows}} ORDER BY 1 DESC, 2 DESC LIMIT :limit) AS picked "
    "CROSS JOIN machine_tasks AS mt ON mt.id = picked.id JOIN machines AS m ON m.id = mt.machine_id "
    "LEFT JOIN machine_states AS s ON s.id = mt.state_id LEFT JOIN tasks AS t ON t.id = mt.task_id"
)


def page(db: Connection, kept: Kept, after: Place | None, size: int) -> tuple[list[dict[str, Any]], int, Place | None]:
    """The first `size` entries past `after` that `kept` keeps, newest first, how many it keeps in all, and the place of
    the last one when more follow it."""
    found: list[tuple[Place, dict[str, Any]]] = []
    total = 0
    for read, machines in (
        (_events, sorted(set(kept.machines) - STATE_ONLY_MACHINES)),
        (_sessions, sorted(set(kept.machines) & STATE_ONLY_MACHINES)),
    ):
        if machines and (kept.subjects is None or kept.subjects):
            entries, count = read(db, kept, _bound(kept, machines, size + 1), after)
            found += entries
            total += count
    found.sort(key=lambda each: each[0], reverse=True)
    shown = found[:size]
    return [entry for _, entry in shown], total, shown[-1][0] if len(found) > size else None


def _bound(kept: Kept, machines: list[str], limit: int) -> dict[str, Any]:
    return {
        "machines": json.dumps(machines),
        "subjects": None if kept.subjects is None else json.dumps(sorted(kept.subjects)),
        "finals": json.dumps([pair for pair in sorted(kept.finals) if pair[0] in machines]),
        "limit": limit,
        "since_on": stored(_time(kept.since)),
        "until_on": stored(_time(kept.until)),
        "since": kept.since,
        "until": kept.until,
    }


def _events(
    db: Connection, kept: Kept, params: dict[str, Any], after: Place | None
) -> tuple[list[tuple[Place, dict[str, Any]]], int]:
    every = kept.subjects is None
    # over every thing, one group of events or states is where the read starts, so only the others are compared
    # an event is rarer than a state
    groups = sorted(kept.terms, key=lambda group: group[0].field)
    named = groups[0] if every and groups else None
    by_event = bool(named) and named[0].field == "event"
    rest = [_clause(group, params, _event_term) for group in kept.terms if group is not named]
    states = _clause(named, params, _state_term) if named and not by_event else "1"
    if by_event:
        params["events"] = json.dumps(sorted({term.value for term in named}))
    past = "1"
    if after:
        # the bound on the time alone is what SQLite seeks the index by
        past = "e.occurred_on <= :before_on AND (e.occurred_on, e.seq) < (:before_on, :before_seq)"
        params |= {"before_on": stored(_time(after.at)), "before_seq": after.seq}
    newest = [_NEWEST] if kept.latest else []
    count = _count_every(db, kept, params) if every else None
    if count is None:  # one pass finds them all, for the count and the page
        source = (_OF_EVENTS if by_event else _OF_STATES if named else _EVERY if every else _NAMED).replace(
            "{states}", states
        )
        held = f"WITH kept AS MATERIALIZED (SELECT e.occurred_on, e.seq {source.replace('{kept}', _all([*rest, *newest]))}) "
        total = "SELECT count(*) FROM kept"
        picked = f"SELECT e.seq FROM kept AS e WHERE {past} {_NEWEST_FIRST}"
    else:
        held, total = "", str(count)
        pick = (_PICK_STATES if named else _PICK_EVERY).replace("{states}", states)
        picked = pick.replace("{kept}", _all([*rest, past, *newest]))
    entries = f"{held}SELECT ({total}), ({_EVENT_ENTRIES.format(picked=picked)})"
    reach = None
    if named and count is not None:
        # a state many pass and few end in is read back to its first event, so the page is sought in late ones first
        reach = db.exec_driver_sql(_REACH, {"before_on": params["until_on"], **params}).scalar()
    found = []
    if reach:
        found = json.loads(db.exec_driver_sql(entries, params | {"since_on": reach}).one()[1])
    if count is None or len(found) < params["limit"]:
        count, rows = db.exec_driver_sql(entries, params).one()
        found = json.loads(rows)
    return [(Place(at, seq, ""), _entry(kept, at, *told)) for at, seq, *told in found], count


def _count_every(db: Connection, kept: Kept, params: dict[str, Any]) -> int | None:
    """How many events of every thing `kept` keeps, or about how many when it asks where many things are now; None when
    so few may match that the page is best found with them."""
    estimated = kept.latest and len(kept.machines) > 1
    if any(term.field != "final" for group in kept.terms for term in group) or (kept.terms and not estimated):
        return None
    if not estimated:
        ended = "1" if kept.until == Kept.until else _ENDED
        count = _COUNT_THEN if kept.timed else _COUNT_EVERY
        if kept.latest:
            count = _COUNT_THINGS_THEN.format(ended=ended)
        return db.exec_driver_sql(count, params).scalar_one()
    placed, laned = (
        _all([f"{row}.{at} >= :since_on AND {row}.{at} < :until_on"] * kept.timed)
        for row, at in (("mt", "active_on"), ("t", "entered_on"))
    )
    index, states, sought = "active", "", ""
    if kept.terms:
        states = f"machine_states AS s ON s.machine_id = m.id AND s.id IN ({_FINALS}) CROSS JOIN "
        index, sought = "state", " AND mt.state_id = s.id"
        laned += f" AND {lane_of('t.id')} IN ({_FINALS})"
    count = _ESTIMATE.format(index=index, states=states, sought=sought, placed=placed, laned=laned)
    return db.exec_driver_sql(count, params).scalar_one()


def _sessions(
    db: Connection, kept: Kept, params: dict[str, Any], after: Place | None
) -> tuple[list[tuple[Place, dict[str, Any]]], int]:
    if any(group[0].field == "final" for group in kept.terms):
        # a machine with no final state keeps nothing, and its rows are most of those read
        ends = {machine for machine, _ in kept.finals}
        params["machines"] = json.dumps([name for name in json.loads(params["machines"]) if name in ends])
    source = _EVERY_ROW if kept.subjects is None else _NAMED_ROWS
    where = [_clause(group, params, _row_term) for group in kept.terms]
    total = db.exec_driver_sql(f"SELECT count(*) {source.format(kept=_all(where))}", params).scalar_one()
    if after:
        where.append(
            f"{NEWEST_AT} <= :after_at AND ({NEWEST_AT}, :session_seq, mt.id) < (:after_at, :after_seq, :after_row)"
        )
        params |= {"session_seq": _SESSION_SEQ} | {f"after_{name}": value for name, value in after._asdict().items()}
    rows = source.format(kept=_all(where))
    found = json.loads(db.exec_driver_sql(_SESSION_ENTRIES.format(rows=rows), params).scalar_one())
    return [(Place(at, _SESSION_SEQ, row), _entry(kept, at, *told, None, 1)) for at, row, *told in found], total


def _entry(
    kept: Kept,
    at: int,
    row: str,
    machine: str,
    key: str,
    task: str | None,
    before: str | None,
    to: str | None,
    event: str,
    by: str | None,
    latest: int,
) -> dict[str, Any]:
    return {
        "id": row,
        "machine": machine,
        "key": key,
        **reply_key_parts(key if task else None),
        "taskId": task,
        "from": before,
        "to": to,
        "event": event,
        "by": by,
        "occurredOn": _time(at),
        "latest": bool(latest),
        "final": (machine, to) in kept.finals,
    }


def _time(at: int) -> datetime:
    return EPOCH + timedelta(microseconds=at)


def _all(where: Sequence[str]) -> str:
    return " AND ".join(where) or "1"


def _clause(group: Sequence[Term], params: dict[str, Any], sql: Callable[[Term, str], str]) -> str:
    either = []
    for term in group:
        name = f"term{len(params)}"
        if term.field != "final":
            params[name] = term.value
        either.append(sql(term, f":{name}"))
    return f"({' OR '.join(either)})"


def _in_state(term: Term, value: str, column: str) -> str:
    return f"{column} IN ({_FINALS if term.field == 'final' else f'SELECT id FROM machine_states WHERE key = {value}'})"


def _event_term(term: Term, value: str) -> str:
    return f"e.event = {value}" if term.field == "event" else _in_state(term, value, "e.state_id")


def _state_term(term: Term, value: str) -> str:
    return _in_state(term, value, "s.id")


def _row_term(term: Term, value: str) -> str:
    return f"{NEWEST_EVENT} = {value}" if term.field == "event" else _in_state(term, value, "mt.state_id")
