"""The one fixed order that picks a task's lane, the same for every lane: the first line that holds wins."""

import json
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, NamedTuple

from starpulse.actor.model.derivation import FACTS, REQUESTS
from starpulse.board.model.bindings import rule_key, tokens
from starpulse.contracts.values.state_values import Role
from starpulse.machine_engine.model.state_roles import StateRoles

#: Every fact that moves a task between lanes, the first that holds and may move winning: a name, or the stored fields a
#: condition reads, a rule taking the place of the most fields it reads all of. Line 1, a lane placed by hand or frozen,
#: is `kept`; a few facts sit off their line, each said beside it.
ORDER: tuple[str | frozenset[str], ...] = (
    # 2. A question for the operator.
    "pr_failing",
    # 3. The work is finished; a merge outside Review passes through Review first, where the same fact closes it. A
    # closed delivery whose work is finished asks nothing, so these go before the question it asks.
    "merged_finished",
    "finished",
    "pr_closed_unmerged",
    frozenset({"requests:ask"}),
    frozenset({"unblocked", "question"}),
    # 4. A blocker is open. A failure's owner closes only when nothing blocks it.
    frozenset({"open_dependencies"}),
    frozenset({"requests:wait"}),
    "owner_stale",
    "start_failed_board",
    # 5. Ready for review, which the board's rules for entering Review must pass too.
    "pr_ready",
    frozenset({"unblocked", "reviewable"}),
    # What takes a task back out of Review.
    frozenset({"owed_criteria"}),
    "phase_resumed",
    "pr_draft",
    "pr_conflicting",
    # A finished task waits where its open proof belongs.
    frozenset({"unmet_sign_off"}),
    frozenset({"unproven"}),
    # 6. The actor gave up on the holder; a session dispatched since then holds the task instead.
    "session_dispatched",
    "start_failed",
    "session_lost_spent",
    # 7. In Progress if it was ever started, else Ready.
    frozenset({"moot_question"}),
    frozenset({"unblocked", "!question"}),
    frozenset({"unused_answer"}),
    frozenset({"unblocked"}),
    frozenset({"heard_waits"}),
    # A wait past its expectation that nothing above releases.
    frozenset({"past_deadline"}),
)

#: The requests carried out before any lane is chosen, so no rule reading one takes part in the order.
CARRIED = tuple(f"requests:{kind}" for kind in ("archive", "close", "freeze", "unfreeze", "move"))


def _out_of(event: str, *roles: str) -> dict[str, str]:
    return dict.fromkeys(roles, event)


#: The event each named fact fires out of each lane role it is watched in. A fact with none here (`pr_failing`,
#: `pr_draft`, `pr_conflicting`) moves a task only where the board's policy declares it.
EVENTS: dict[str, dict[str, str]] = {
    "merged_finished": _out_of("MERGED", Role.READY, Role.WORKING, Role.ATTENTION, Role.REVIEW, Role.WAITING),
    "finished": _out_of("FINISHED", Role.READY, Role.WORKING, Role.ATTENTION, Role.REVIEW, Role.WAITING),
    "pr_closed_unmerged": _out_of("PR_CLOSED_UNMERGED", Role.READY, Role.WORKING, Role.REVIEW, Role.WAITING),
    "owner_stale": _out_of("CLOSE", Role.READY),
    "start_failed_board": {
        **_out_of("WAIT_ON_DEPS", Role.READY),
        **_out_of("PARK_ON_CRITERIA", Role.WORKING, Role.REVIEW),
    },
    "pr_ready": _out_of("REVIEW", Role.WORKING, Role.ATTENTION),
    "phase_resumed": _out_of("SEND_BACK", Role.REVIEW),
    "session_dispatched": {**_out_of("CLAIM", Role.READY), **_out_of("RESUME", Role.ATTENTION)},
    "start_failed": _out_of("START_FAILED", Role.READY, Role.WORKING, Role.REVIEW),
    "session_lost_spent": _out_of("NO_PROGRESS", Role.WORKING),
}

#: The condition rules every board gets until its policy has one for the same lane and event: `{role, event, condition}`.
BUILTIN: list[dict[str, Any]] = json.loads(Path(__file__).with_name("builtin_moves.json").read_text())


def rank(fact: str) -> int | None:
    """The place of `fact` in `ORDER`, after every listed one for a condition no line names; None for a fact that takes
    no part in choosing a lane."""
    if fact in ORDER:
        return ORDER.index(fact)
    if not fact.startswith(("{", "requests:")):
        return None
    reads = tokens(fact)
    if reads.intersection(CARRIED):
        return None
    matched = [(len(line), -at) for at, line in enumerate(ORDER) if isinstance(line, frozenset) and line <= reads]
    return -max(matched)[1] if matched else len(ORDER)


def watched(
    declared: Mapping[str, Mapping[str, str]], roles: StateRoles, moves: Mapping[tuple[str, str], str]
) -> dict[str, dict[str, str]]:
    """Each lane's `{fact: event}`: the policy's `declared` rows, and for a lane with a role every fact of `EVENTS` the
    board has a move for, then every `BUILTIN` rule whose lane and event no declared condition has. A declared row names
    its fact's event."""
    lanes = {
        Role.READY: roles.ready,
        Role.WAITING: roles.waiting,
        Role.WORKING: roles.working,
        Role.REVIEW: roles.review,
        Role.ATTENTION: roles.attention,
    }
    drawn = {(source, event.partition(":")[0]) for source, event in moves}
    held = {lane: dict(facts) for lane, facts in declared.items()}
    for fact, events in EVENTS.items():
        for role, event in events.items():
            if (lane := lanes[role]) and (lane, event) in drawn:
                held.setdefault(lane, {}).setdefault(fact, event)
    ruled = {(lane, event) for lane, facts in declared.items() for fact, event in facts.items() if fact.startswith("{")}
    for row in BUILTIN:
        lane, event = lanes[row["role"]], row["event"]
        if lane and (lane, event) in drawn and (lane, event) not in ruled:
            held.setdefault(lane, {}).setdefault(rule_key(row["condition"]), event)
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
    fact, a task field only a condition can test, or a row its own lane order already supplies."""
    supplied = watched({}, roles, moves_of(machine))
    named = FACTS.keys() | REQUESTS
    return [
        (lane, fact)
        for lane, facts in declared.items()
        for fact, event in facts.items()
        if not fact.startswith("{") and (fact not in named or supplied.get(lane, {}).get(fact) == event)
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
    """The first fact by `rank` that `lane` watches, holds and may move the task, else None: it keeps its lane. No move
    to Needs attention is made while a turn is open, none into Review unless `review_passes`, and none the board's guard
    `barred`. It reads and writes nothing itself."""
    for _, fact in sorted(((at, fact) for fact in watches if (at := rank(fact)) is not None), key=lambda each: each[0]):
        if (held := holds(fact)) is None:
            continue
        target = target_of(fact)
        if target == lane or (target == roles.attention and turn_open):
            continue
        if target is not None and (barred(fact, target) or (target == roles.review and not review_passes(fact, held))):
            continue
        return Pick(fact, target, held)
    return None
