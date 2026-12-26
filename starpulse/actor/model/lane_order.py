"""The one fixed order that picks a task's lane, the same for every lane: the first line that holds wins."""

from collections.abc import Callable, Mapping, Sequence
from typing import Any, NamedTuple

from starpulse.actor.model.derivation import FACTS
from starpulse.machine_engine.model.state_roles import StateRoles

#: Every fact that moves a task between lanes, the first that holds and may move winning. Line 1, a lane placed by hand
#: or frozen, is `kept`; a few facts sit off their line, each said beside it.
ORDER = (
    # 2. A question for the operator.
    "pr_failing",
    # 3. The work is finished; a merge outside Review passes through Review first, where the same fact closes it. A
    # closed delivery whose work is finished asks nothing, so these go before the question it asks.
    "merged_finished",
    "finished",
    "pr_closed_unmerged",
    "ask_requested",
    "deps_done_asked",
    # 4. A blocker is open. A failure's owner closes only when nothing blocks it.
    "deps_unresolved",
    "wait_requested",
    "owner_stale",
    "start_failed_board",
    # 5. Ready for review, which the board's rules for entering Review must pass too.
    "pr_ready",
    "deps_done_with_pr",
    # What takes a task back out of Review.
    "operator_pushback",
    "phase_resumed",
    "pr_draft",
    "pr_conflicting",
    # A finished task waits where its open proof belongs.
    "sign_off_owed",
    "proof_awaited",
    # 6. The actor gave up on the holder; a session dispatched since then holds the task instead.
    "session_dispatched",
    "start_failed",
    "session_lost_spent",
    # 7. In Progress if it was ever started, else Ready.
    "deps_done_unasked",
    "answer_recorded",
    "deps_done",
    "criteria_met",
    # A wait past its expectation that nothing above releases.
    "overdue",
)


def _out_of(event: str, *roles: str) -> dict[str, str]:
    return dict.fromkeys(roles, event)


#: The event each fact fires out of each lane role it is watched in. A fact with none here (`pr_failing`, `pr_draft`,
#: `pr_conflicting`) moves a task only where the board's policy declares it.
EVENTS: dict[str, dict[str, str]] = {
    "merged_finished": _out_of("MERGED", "ready", "working", "attention", "review", "waiting"),
    "finished": _out_of("FINISHED", "ready", "working", "attention", "review", "waiting"),
    "pr_closed_unmerged": _out_of("PR_CLOSED_UNMERGED", "ready", "working", "review", "waiting"),
    "ask_requested": _out_of("DEFER", "working"),
    "deps_done_asked": _out_of("REASK", "waiting"),
    "sign_off_owed": {**_out_of("DEFER", "working"), **_out_of("REASK", "waiting"), **_out_of("DEMOTE", "review")},
    "proof_awaited": _out_of("PARK_ON_CRITERIA", "working", "attention", "review"),
    "deps_unresolved": {
        **_out_of("WAIT_ON_DEPS", "ready"),
        **_out_of("PARK_ON_TASK", "working"),
        **_out_of("WAIT_ON_DEPS_LATE", "attention", "review"),
    },
    "wait_requested": _out_of("PARK_ON_CRITERIA", "working", "attention", "review"),
    "owner_stale": _out_of("CLOSE", "ready"),
    "start_failed_board": {**_out_of("WAIT_ON_DEPS", "ready"), **_out_of("PARK_ON_CRITERIA", "working", "review")},
    "pr_ready": _out_of("REVIEW", "working", "attention"),
    "deps_done_with_pr": _out_of("DEPS_DONE_REVIEW", "waiting"),
    "operator_pushback": _out_of("SEND_BACK", "review"),
    "phase_resumed": _out_of("SEND_BACK", "review"),
    "session_dispatched": {**_out_of("CLAIM", "ready"), **_out_of("RESUME", "attention")},
    "start_failed": _out_of("START_FAILED", "ready", "working", "review"),
    "session_lost_spent": _out_of("NO_PROGRESS", "working"),
    "deps_done_unasked": _out_of("RESUME", "attention"),
    "answer_recorded": _out_of("RESUME", "attention"),
    "deps_done": _out_of("DEPS_DONE", "waiting"),
    "criteria_met": _out_of("CRITERIA_MET", "waiting"),
    "overdue": _out_of("OVERDUE", "waiting"),
}


def watched(
    declared: Mapping[str, Mapping[str, str]], roles: StateRoles, moves: Mapping[tuple[str, str], str]
) -> dict[str, dict[str, str]]:
    """Each lane's `{fact: event}`: the policy's `declared` rows, and for a lane with a role every fact of `EVENTS` the
    board has a move for. A declared row names its fact's event."""
    # `roles.waiting` is the lane a declared row waits for criteria in; a board with no such row that names no roles of
    # its own declares the role alone
    declared_waiting = (
        None if roles.meanings else next((lane for lane, role in roles.roles.items() if role == "waiting"), None)
    )
    lanes = {
        "ready": roles.ready,
        "waiting": roles.waiting or declared_waiting,
        "working": roles.working,
        "review": roles.review,
        "attention": roles.attention,
    }
    drawn = {(source, event.partition(":")[0]) for source, event in moves}
    held = {lane: dict(facts) for lane, facts in declared.items()}
    for fact, events in EVENTS.items():
        for role, event in events.items():
            if (lane := lanes[role]) and (lane, event) in drawn:
                held.setdefault(lane, {}).setdefault(fact, event)
    return held


def moves_of(machine: Mapping[str, Any]) -> dict[tuple[str, str], str]:
    """`{(lane, event): target lane}` for the transitions of a drawn machine (`snapshot.describe`), and the same moves
    under `(lane, "<event>:<target>")`, which tells an event that leads to several lanes which one a request names."""
    moves = {(move["source"], move["event"]): move["target"] for move in machine["transitions"]}
    return moves | {
        (move["source"], f"{move['event']}:{move['target']}"): move["target"] for move in machine["transitions"]
    }


def unread(
    declared: Mapping[str, Mapping[str, str]], roles: StateRoles, machine: Mapping[str, Any]
) -> list[tuple[str, str]]:
    """The `(lane, fact)` rows of `declared` that the task actor never reads on the drawn board `machine`: an unknown
    fact, or a row its own lane order already supplies."""
    supplied = watched({}, roles, moves_of(machine))
    return [
        (lane, fact)
        for lane, facts in declared.items()
        for fact, event in facts.items()
        if fact not in FACTS or supplied.get(lane, {}).get(fact) == event
    ]


def kept(agent: Mapping[str, Any], placed: Sequence[Any] | None, now: Sequence[Any]) -> bool:
    """Line 1 of the order: the task is frozen, or was placed by hand and its facts have not changed since. `placed` and
    `now` are `[lane, digest of the facts, the newest event's dispatch time or None]`; a later event that is no dispatch
    changes nothing, a new dispatch ends the placement."""
    if agent.get("frozen"):
        return True
    return bool(placed) and list(placed[:2]) == list(now[:2]) and now[2] in (None, placed[2])


class Pick(NamedTuple):
    """The fact that moves a task, the lane it moves to (None: the board declares no move) and what the fact holds."""

    fact: str
    target: str | None
    held: Any


def pick_lane(
    lane: str,
    watches: Mapping[str, str],
    roles: StateRoles,
    *,
    turn_open: bool,
    holds: Callable[[str], Any],
    target_of: Callable[[str], str | None],
    barred: Callable[[str, str], bool],
    review_passes: Callable[[str, Any], bool],
) -> Pick | None:
    """The first fact of `ORDER` that `lane` watches, holds and may move the task, else None: it keeps its lane. No move
    to Needs attention is made while a turn is open, none into Review unless `review_passes`, and none the board's guard
    `barred`. It reads and writes nothing itself."""
    for fact in ORDER:
        if fact not in watches or (held := holds(fact)) is None:
            continue
        target = target_of(fact)
        if target == lane or (target == roles.attention and turn_open):
            continue
        if target is not None and (barred(fact, target) or (target == roles.review and not review_passes(fact, held))):
            continue
        return Pick(fact, target, held)
    return None
