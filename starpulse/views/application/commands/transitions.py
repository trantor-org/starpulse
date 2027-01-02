"""`POST /api/v1/machines/{name}:transition` sends a thing one event of its machine, and
`GET /api/v1/machines/{name}/transitions` lists the events it may be sent now.

The machine's definition says where an event leads and who may send it. A task's move on the Board is then made as the
edit of its lane is, so every rule that judges that edit judges the move. A phase is left only by the event
`:finishPhase` would record. Any other machine's event is appended to the event log, which places it."""

import uuid
from collections.abc import Callable, Mapping, Sequence
from typing import Any, NamedTuple

from starpulse.actor.model.move_rules import reads_field
from starpulse.board.model.board_feed import BoardFeed
from starpulse.board.model.writes import AGENT, ANONYMOUS, OPERATOR
from starpulse.contracts.api.dto.errors import (
    NoSuchTransition,
    NotAWriter,
    NotHere,
    Refusal,
    SeveralTargets,
    TransitionNotAppended,
    Unimplemented,
    UnknownEvent,
    Unprocessable,
)
from starpulse.contracts.api.dto.v1.transitions import (
    AllowedTransitionV1,
    TransitionRequestV1,
    TransitionV1,
)
from starpulse.contracts.policies.guards import Move
from starpulse.contracts.tasks.keys import reply_key_parts
from starpulse.contracts.values.spelling import spelled
from starpulse.event_log.schema.stamps import iso
from starpulse.machine_engine.model.runner import block_holds
from starpulse.machine_engine.model.state_roles import READY, WORKING
from starpulse.machine_engine.model.transitions import Table
from starpulse.views.application.commands.guard import held_fields, held_task
from starpulse.views.application.commands.phases import phase_end
from starpulse.views.application.commands.tasks import Onto, asked_move, located
from starpulse.views.application.commands.tasks_v1 import actor_of, move_task_v1, named_by
from starpulse.views.model.machine_shape import BOARD

Kinds = Callable[[], Sequence[Mapping[str, Any]]]
#: Appends `(machine, event, actor, task, run, at)`, exactly one of `task` and `run` named; None when the log refused it.
#: Appends (machine, event, actor, task, run, time) under the event id given; None when the log refused it.
Record = Callable[[str, str, str, str | None, str | None, float, str], object]


class _Edge(NamedTuple):
    event: str
    to: str


class _Thing(NamedTuple):
    """A task or run in a machine: its key, whether a task holds that key, its state and the events it takes there.
    `ends` is, for the phase machine alone, the events `:finishPhase` would record now, the last leaving `state`."""

    machine: str
    drawn: Mapping[str, Any]
    key: str
    is_task: bool
    state: str
    edges: list[_Edge]
    ends: list[str] | None = None


def _found(machine: str, key: str, feed: BoardFeed, kinds: Kinds) -> _Thing:
    """The thing `key` names in `machine`; raises the 404 for a machine or a thing that is not here. A task no event has
    moved in a machine is in its initial state."""
    if (drawn := feed.machines.get(machine)) is None:
        raise NotHere(noun="machine", ref=machine, known=sorted(feed.machines)).refused()
    if machine == BOARD:
        task, archived, _ = located(feed, key)
        state = feed.lane_of(task)[1] or ""
        leaves = [] if archived else [t for t in drawn["transitions"] if t["source"] == state]
        return _Thing(machine, drawn, task, True, state, _open(leaves))
    name, lane = feed.lane_of(key)
    placed = feed.machine_task(machine, name)
    if placed is None and lane is None:
        raise NotHere(noun=f"thing in {machine}", ref=key).refused()
    table = Table(dict(drawn))
    state = table.read(placed["state"]) if placed else table.initial
    ends = None
    if machine == feed.phase_machine:
        row = held_task(feed, name, lean=True) if lane is not None else None
        ending = phase_end(row, feed, kinds) if row else None
        # the phase of the task's own path, which can start after the machine's initial one
        state, ends = (ending[0], ending[2] if ending[1] else []) if ending else (state, [])
    here = frozenset({state})
    leaves = [t for t in drawn["transitions"] if (t["source"], t["target"]) in table.steps(here, t["event"])]
    return _Thing(machine, drawn, name, lane is not None, state, _open(leaves), ends)


def _open(transitions: Sequence[Mapping[str, Any]]) -> list[_Edge]:
    """The `transitions` whose `if` holds: a call states no fact, so one that asks for a fact is never taken."""
    needs = ((t, (t.get("guard") or {}).get("if")) for t in transitions)
    return list(dict.fromkeys(_Edge(t["event"], t["target"]) for t, when in needs if not when or block_holds(when, {})))


def _unsent(thing: _Thing, event: str, actor: str, feed: BoardFeed) -> Refusal | None:
    """The refusal of an `actor` the definition does not name as a writer of `event`. On the Board a session may also
    send the event the task actor makes at a session's request."""
    writers = _writers(thing, event)
    if not writers or actor in writers:
        return None
    if thing.machine == BOARD and actor in (AGENT, ANONYMOUS):
        facts = feed.roles.waits.get(thing.state, {})
        if event in {made for fact, made in facts.items() if reads_field(fact, "requests:move", "requests:close")}:
            return None
    return NotAWriter(event=event, actor=actor, writers=writers).refused()


def _writers(thing: _Thing, event: str) -> list[str]:
    return list(dict.fromkeys(writer["actor"] for writer in thing.drawn.get("writers", {}).get(event, [])))


def _unplaced(thing: _Thing, event: str) -> Refusal | None:
    """The refusal of an event of a machine other than the Board that leads to several states from here: the event log
    keeps the event alone, so it would place it nowhere."""
    if thing.machine == BOARD or Table(dict(thing.drawn)).target(thing.state, event) is not None:
        return None
    leads = (t["target"] for t in thing.drawn["transitions"] if (t["source"], t["event"]) == (thing.state, event))
    targets = list(dict.fromkeys(leads))
    return SeveralTargets(event=event, state=thing.state, targets=targets, chooses=False).refused()


def _off_path(thing: _Thing, event: str) -> Refusal | None:
    """The refusal of an event of the phase machine that does not end the phase as `:finishPhase` ends it."""
    if thing.ends is None or event in thing.ends[-1:]:
        return None
    return NoSuchTransition(key=thing.key, state=thing.state, event=event, events=thing.ends[-1:]).refused()


def _chosen(thing: _Thing, event: str, to: str | None) -> _Edge:
    """The edge `event` takes from where `thing` is, to `to` when named; raises the refusal of none or several."""
    declared = list(dict.fromkeys(t["event"] for t in thing.drawn["transitions"]))
    if (sent := spelled(event, declared)) not in declared:
        raise UnknownEvent(machine=thing.machine, event=event, events=declared).refused()
    aim = None if to is None else spelled(to, [state["id"] for state in thing.drawn["states"]])
    taken = [edge for edge in thing.edges if edge.event == sent and aim in (None, edge.to)]
    if not taken:
        events = list(dict.fromkeys(edge.event for edge in thing.edges))
        leads = [edge.to for edge in thing.edges if edge.event == sent]
        raise NoSuchTransition(
            key=thing.key, state=thing.state, event=sent, to=aim, targets=leads, events=events
        ).refused()
    if (unplaced := _unplaced(thing, sent)) is not None:
        raise unplaced
    if len(taken) > 1:
        targets = [edge.to for edge in taken]
        raise SeveralTargets(event=sent, state=thing.state, targets=targets, chooses=True).refused()
    return taken[0]


def transition(
    request: TransitionRequestV1,
    machine: str,
    writer: str,
    onto: Onto,
    *,
    record: Record | None,
    kinds: Kinds,
    clock: Callable[[], float],
) -> TransitionV1:
    """Send `request`'s event as the header's `writer`; the move has no `occurredOn` while the task actor has to make it."""
    feed, actor, comment = onto.feed, actor_of(writer), (request.comment or "").strip()
    # held from the read of its state to the write: two calls that leave one state land once
    with feed.recording_of(_found(machine, request.key, feed, kinds).key):
        thing = _found(machine, request.key, feed, kinds)
        edge = _chosen(thing, request.event, request.to)
        if (unsent := _unsent(thing, edge.event, actor, feed)) is not None:
            raise unsent
        if machine == BOARD:
            pending, warnings = _moved_task(thing, edge, writer, comment, onto)
            return _task_move(thing, edge, actor, pending, warnings, feed, clock)
        if comment and not thing.is_task:
            raise Unprocessable(error=f"{thing.key} is no task, so a move of it takes no comment").refused()
        if (off_path := _off_path(thing, edge.event)) is not None:
            raise off_path
        if record is None:
            raise Unimplemented().refused()
        if comment:  # ahead of the move: a comment the board refuses moves nothing
            move_task_v1(writer, thing.key, onto, comment=comment)
        at, (task, run) = clock(), (thing.key, None) if thing.is_task else (None, thing.key)
        for event in thing.ends or [edge.event]:
            appended = str(uuid.uuid7())
            if record(machine, event, actor, task, run, at, appended) is None:
                raise TransitionNotAppended(key=thing.key, event=event).refused()
        if comment and actor == OPERATOR:
            _tell_holder(thing, edge.event, onto)
        return _entry(thing, edge, feed, row=feed.event_row(appended), by=actor, at=iso(at), warnings=[])


def _tell_holder(thing: _Thing, event: str, onto: Onto) -> None:
    """Wake the running holder of the task to read the comment a person sent with `event`. A session that ended, or that
    the task's lane closes, finds it when it resumes: a wake would open it again. A Board move needs none: its own
    `moved` event wakes the holder, once the task actor has written the move and its comment."""
    roles, held = onto.feed.roles, held_fields(onto.feed, thing.key)
    if onto.tell is None or onto.live is None or held is None:
        return
    keeps_session = held["state"] in (roles.working, roles.review, roles.attention)
    if keeps_session and held["assignee"] and onto.live(held["assignee"]):
        onto.tell(thing.key, f"Read the operator's newest comment on {thing.key}, sent with {event} of {thing.machine}")


def _moved_task(thing: _Thing, edge: _Edge, writer: str, comment: str, onto: Onto) -> tuple[bool, list[str]]:
    """Make the edit that moves the task along `edge`, as the page or an agent sends it today."""
    roles, session = onto.feed.roles, actor_of(writer) in (AGENT, ANONYMOUS)
    said = {"comment": comment} if comment else {}
    etag = onto.feed.etag(thing.key)  # read under the lock: a write by another process since is refused as stale
    if session and asked_move(roles, thing.state, edge.to):
        if not comment:
            raise Unprocessable(error=f"a session's {edge.event} needs a `comment` saying why").refused()
        return move_task_v1(writer, thing.key, onto, etag=etag, move_to=edge.to, **said)
    closes = session and edge.to == roles.resting_end
    reopens = not session and thing.state == roles.resting_end and edge.to in (roles.meant(WORKING), roles.meant(READY))
    if comment and (closes or reopens):  # why a task closes or reopens is its `reason`
        said = {"reason": comment}
    return move_task_v1(writer, thing.key, onto, etag=etag, changes={"status": edge.to}, **said)


def _task_move(
    thing: _Thing,
    edge: _Edge,
    actor: str,
    pending: bool,
    warnings: list[str],
    feed: BoardFeed,
    clock: Callable[[], float],
) -> TransitionV1:
    """The move of a task the Board's history holds, or the one the task actor still has to make."""
    if pending:
        return _entry(thing, edge, feed, row=None, by=actor, at=None, warnings=warnings)
    logged = feed.task_events(thing.key, BOARD).get(BOARD, [])
    if not logged or logged[-1][1] != edge.to:
        return _entry(thing, edge, feed, row=None, by=actor, at=iso(clock()), warnings=warnings)
    event, _, at, appended, by = logged[-1]
    made = _Edge(event or edge.event, edge.to)
    return _entry(thing, made, feed, row=feed.event_row(appended), by=by or actor, at=iso(at), warnings=warnings)


def _entry(
    thing: _Thing,
    edge: _Edge,
    feed: BoardFeed,
    *,
    row: str | None,
    by: str,
    at: str | None,
    warnings: list[str],
) -> TransitionV1:
    finals = {state["id"] for state in thing.drawn["states"] if state["final"]}
    return TransitionV1.model_validate(
        {
            "id": row,
            "machine": thing.machine,
            "key": thing.key,
            **reply_key_parts(thing.key if thing.is_task else None),
            "taskId": feed.uuids([thing.key]).get(thing.key) if thing.is_task else None,
            "from": thing.state,
            "to": edge.to,
            "event": edge.event,
            "by": by,
            "occurredOn": at,
            "latest": at is not None,
            "final": edge.to in finals,
            "warnings": warnings,
        }
    )


def allowed_transitions(
    key: str, machine: str, writer: str, feed: BoardFeed, kinds: Kinds
) -> tuple[str, list[AllowedTransitionV1]]:
    """Where the thing `key` names is, as `machine/key/state`, and the events the machine declares from there, each
    judged for the header's `writer`."""
    with feed.pinned_rows():  # the task's row is read once
        thing = _found(machine, key, feed, kinds)
        moves = feed.moves_of(thing.key) if machine == BOARD else {}
        rows = [_judged(thing, edge, writer, moves, feed) for edge in thing.edges]
    return f"{machine}/{thing.key}/{thing.state}", rows


def _judged(
    thing: _Thing, edge: _Edge, writer: str, moves: Mapping[str, dict[str, Any]], feed: BoardFeed
) -> AllowedTransitionV1:
    actor = actor_of(writer)
    if (unsent := _unsent(thing, edge.event, actor, feed)) is not None:
        return _row(thing, edge, Move(allowed=False, reason=str(unsent.model.error)), sendable=False)
    if (refused := _unplaced(thing, edge.event) or _off_path(thing, edge.event)) is not None:
        return _row(thing, edge, Move(allowed=False, reason=str(refused.model.error)))
    if thing.machine != BOARD:
        return _row(thing, edge, Move(allowed=True))
    if (raw := moves.get(edge.to)) is None:
        return _row(thing, edge, Move(allowed=False, reason=f"{edge.event} leaves the task in {edge.to}"))
    move = Move.read(raw)
    asks = actor in (AGENT, ANONYMOUS)
    if asks and (asked_move(feed.roles, thing.state, edge.to) or _closes(thing, edge, writer, feed)):
        move = move.model_copy(update={"writers": ()})  # the task actor makes it, so only the rules judge the session
    return _row(thing, edge, move.for_actor(actor))


def _closes(thing: _Thing, edge: _Edge, writer: str, feed: BoardFeed) -> bool:
    """Whether the move is a close that the machine lets the session `writer` names, by its role, make with a reason."""
    session = "" if writer == AGENT else writer.rpartition(":")[2]  # `agent` is an agent with no session
    allowed, session = feed.roles.policy.get("close_with_reason", ()), named_by(writer).get("session", "")
    if edge.to != feed.roles.resting_end:
        return False
    if "anyone" in allowed:
        return True
    if not (allowed and session):
        return False
    held = (held_fields(feed, thing.key) or {}).get("assignee") == session
    return ("holder" if held else "non_holder") in allowed


def _row(thing: _Thing, edge: _Edge, move: Move, *, sendable: bool = True) -> AllowedTransitionV1:
    return AllowedTransitionV1(
        event=edge.event,
        to=edge.to,
        allowed=move.allowed,
        sendable=sendable,
        writers=_writers(thing, edge.event),
        reason="" if move.allowed else move.reason,
        skill=move.skill,
        warnings=list(move.warnings),
    )
