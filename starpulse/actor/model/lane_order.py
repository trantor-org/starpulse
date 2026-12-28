"""The one fixed order that picks a task's lane, the same for every lane: the first line that holds wins."""

import json
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, NamedTuple

from starpulse.actor.model.derivation import FIELDS, REQUESTS
from starpulse.board.model.bindings import SESSION_FIELDS, rule_key, tokens
from starpulse.contracts.values.state_values import Role
from starpulse.machine_engine.model.state_roles import StateRoles

#: Every stored field whose rule moves a task between lanes, the first that holds and may move winning, a rule taking the
#: place of the most fields it reads all of. Line 1, a lane placed by hand or frozen, is `kept`; a few sit off their line,
#: each said beside it.
ORDER: tuple[frozenset[str], ...] = tuple(
    frozenset(line.split())
    for line in (
        # 2. A question for the operator.
        "failing_pulls",
        # 3. The work is finished; a merge outside Review passes through Review first, where the same fact closes it. A
        # closed delivery whose work is finished asks nothing, so these go before the question it asks.
        "finished_merge",
        "finished_unmerged",
        "closed_pulls",
        "requests:ask",
        "unblocked question",
        # 4. A blocker is open. A failure's owner closes only when nothing blocks it.
        "open_dependencies",
        "requests:wait",
        "stale_owner",
        "board_start_failure",
        # 5. Ready for review, which the board's rules for entering Review must pass too.
        "ready_pulls",
        "unblocked reviewable",
        # What takes a task back out of Review.
        "owed_criteria",
        "resumed_phase",
        "draft_pulls",
        "conflicting_pulls",
        # A finished task waits where its open proof belongs.
        "unmet_sign_off",
        "unproven",
        # 6. The actor gave up on the holder; a session dispatched since then holds the task instead.
        "dispatch_in",
        "failed_start",
        "lost_again",
        # 7. In Progress if it was ever started, else Ready.
        "moot_question",
        "unblocked !question",
        "unused_answer",
        "unblocked",
        "heard_waits",
        # A wait past its expectation that nothing above releases.
        "past_deadline",
    )
)

#: The requests carried out before any lane is chosen, so no rule reading one takes part in the order.
CARRIED = tuple(f"requests:{kind}" for kind in ("archive", "close", "freeze", "unfreeze", "move"))

#: The fields about pull requests, sessions, starts, finishes and stale owners. The built-in rule on one gives way only
#: to a policy rule testing that field, and such a policy rule leaves every other built-in rule in place.
_OWN_RULE = SESSION_FIELDS | frozenset(
    [
        "finished_merge",
        "finished_unmerged",
        "closed_pulls",
        "ready_pulls",
        "failing_pulls",
        "draft_pulls",
        "conflicting_pulls",
        "resumed_phase",
        "stale_owner",
        "dispatch_in",
        "failed_start",
        "lost_again",
        "board_start_failure",
    ]
)

#: The condition rules every board gets until its policy takes their place (`watched`): `{role, event, condition}`.
BUILTIN: list[dict[str, Any]] = json.loads(Path(__file__).with_name("builtin_moves.json").read_text())


#: The `(role, condition, event)` of each built-in rule on a field of `_OWN_RULE`: a policy rule on one, in that role's
#: lane, that says its own words words a move the board makes by itself.
OWN_MOVES = tuple(
    (row["role"], row["condition"], row["event"]) for row in BUILTIN if tokens(rule_key(row["condition"])) & _OWN_RULE
)


def rank(fact: str) -> int | None:
    """The place of `fact` in `ORDER`, after every listed one for a condition no line names; None for a fact that takes
    no part in choosing a lane."""
    if not fact.startswith(("{", "requests:")) and fact not in FIELDS:
        return None
    reads = tokens(fact)
    if reads & SESSION_FIELDS or reads.intersection(CARRIED):
        return None
    matched = [(len(line), -at) for at, line in enumerate(ORDER) if line <= reads]
    return -max(matched)[1] if matched else len(ORDER)


def watched(
    declared: Mapping[str, Mapping[str, str]], roles: StateRoles, moves: Mapping[tuple[str, str], str]
) -> dict[str, dict[str, str]]:
    """Each lane's `{fact: event}`: the policy's `declared` rows, and for a lane with a role every `BUILTIN` rule no
    declared condition takes the place of, where the board has a move for it. A condition takes the place of the rules of
    its lane and event: one testing a field of `_OWN_RULE` only of the rule on that field, any other of the rest."""
    lanes = {
        Role.READY: roles.ready,
        Role.WAITING: roles.waiting,
        Role.WORKING: roles.working,
        Role.REVIEW: roles.review,
        Role.ATTENTION: roles.attention,
    }
    drawn = {(source, event.partition(":")[0]) for source, event in moves}
    held = {lane: dict(facts) for lane, facts in declared.items()}
    ruled = {
        (lane, event, field)
        for lane, facts in declared.items()
        for fact, event in facts.items()
        if fact.startswith("{")
        for field in tokens(fact) & _OWN_RULE or {""}
    }
    for row in BUILTIN:
        lane, event, key = lanes[row["role"]], row["event"], rule_key(row["condition"])
        field = next(iter(tokens(key) & _OWN_RULE), "")
        if lane and (lane, event) in drawn and (lane, event, field) not in ruled:
            held.setdefault(lane, {}).setdefault(key, event)
    return held


def moves_of(machine: Mapping[str, Any]) -> dict[tuple[str, str], str]:
    """`{(lane, event): target lane}` for the transitions of a drawn machine (`snapshot.describe`), and the same moves
    under `(lane, "<event>:<target>")`, which tells an event that leads to several lanes which one a request names."""
    moves = {(move["source"], move["event"]): move["target"] for move in machine["transitions"]}
    return moves | {
        (move["source"], f"{move['event']}:{move['target']}"): move["target"] for move in machine["transitions"]
    }


def unread(declared: Mapping[str, Mapping[str, str]]) -> list[tuple[str, str]]:
    """The `(lane, fact)` rows of `declared` that the task actor never reads: a bare name that is no pending request, such
    as an unknown one or a task field only a condition can test."""
    return [
        (lane, fact)
        for lane, facts in declared.items()
        for fact in facts
        if not fact.startswith("{") and fact not in REQUESTS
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
