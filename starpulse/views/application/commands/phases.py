"""`POST /api/v1/tasks/{id}:finishPhase` ends the phase a working task is in with the one outcome the phase declares,
by appending the phase machine's event that enters the next phase of the task's kind."""

from collections.abc import Callable, Mapping, Sequence
from typing import Any

from starpulse.actor.model.derivation import entered
from starpulse.board.model.board_feed import BoardFeed
from starpulse.contracts.api.dto.errors import PhaseNotAppended, PhaseNotCurrent, UndeclaredOutcome, Unimplemented
from starpulse.contracts.api.dto.requests import TaskFinishPhaseRequest
from starpulse.contracts.values.spelling import spelled
from starpulse.machine_engine.model.phase import standing
from starpulse.views.application.commands.guard import held_task, not_held, with_request


@with_request(TaskFinishPhaseRequest, "Ending a task's phase")
def finish_phase(
    request: TaskFinishPhaseRequest,
    task: str,
    feed: BoardFeed,
    kinds: Callable[[], Sequence[Mapping[str, Any]]],
    record: Callable[[str, str, str], object] | None,
) -> None:
    """End `task`'s phase: a 409 when it is not in `request.phase` or pull requests report that phase's outcome, a 422
    when the phase declares no such outcome, a 502 when the event log refuses the end. The next phase is the one after
    it on the path of the task's kind, else on the configured sequence."""
    if record is None:
        raise Unimplemented().refused()
    # one end of a task's phase at a time: the check below holds until its events are appended
    with feed.recording_of(_held(feed, task)["id"]):
        _end_phase(request, _held(feed, task), feed, kinds, record)


def _held(feed: BoardFeed, task: str) -> dict:
    if (row := held_task(feed, task, lean=True)) is None:
        raise not_held(feed, task)
    return row


def phase_end(
    row: dict[str, Any], feed: BoardFeed, kinds: Callable[[], Sequence[Mapping[str, Any]]]
) -> tuple[str, str, list[str]] | None:
    """The phase the task `row` is in, the outcome that ends it and the events its end records; None when no call may end
    it: the task is not at work, is in the last phase of its path or in one its pull requests report."""
    name = feed.phase_machine or ""
    machine = feed.machines.get(name) or {"states": (), "transitions": ()}
    states = {state["id"]: state for state in machine["states"]}
    listed = next((kind["path"] for kind in kinds() if kind["key"] == row.get("kind")), None)
    path = [phase for phase in listed or feed.sequence(row) if phase in states]
    if row["state"] != feed.roles.working or not path:
        return None
    initial = next(phase for phase, state in states.items() if state["initial"])
    current = standing(states, feed.machine_task(name, row["id"]), entered(row)) or initial
    steps = []
    if current == initial and current not in path:  # a path that skips the initial phase starts at its own first
        steps.append((current, path[0]))
        current = path[0]
    if current not in path[:-1] or states[current].get("pulls"):
        return None
    steps.append((current, path[path.index(current) + 1]))
    # reversed: of two events on one step the first declared wins
    events = {(m["source"], m["target"]): m["event"] for m in reversed(machine["transitions"])}
    if not all(step in events for step in steps):
        return None
    return current, states[current].get("outcome") or "", [events[step] for step in steps]


def _end_phase(
    request: TaskFinishPhaseRequest,
    row: dict,
    feed: BoardFeed,
    kinds: Callable[[], Sequence[Mapping[str, Any]]],
    record: Callable[[str, str, str], object],
) -> None:
    ending = phase_end(row, feed, kinds)
    if ending is None or spelled(request.phase, [ending[0]]) != ending[0]:
        raise PhaseNotCurrent(task=row["id"], phase=request.phase).refused()
    current, declared, events = ending
    if not declared or spelled(request.outcome, [declared]) != declared:
        raise UndeclaredOutcome(phase=current, outcome=request.outcome, declared=declared).refused()
    for event in events:
        if record(feed.phase_machine or "", event, row["id"]) is None:
            raise PhaseNotAppended(task=row["id"], event=event).refused()
