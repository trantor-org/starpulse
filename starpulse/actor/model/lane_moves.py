"""Which rule of a lane moves its task. The rules' own conditions exclude each other, so the order they are read in means
nothing."""

from collections.abc import Callable, Mapping, Sequence
from typing import Any, NamedTuple

from starpulse.actor.model.derivation import REQUESTS, Held
from starpulse.board.model.bindings import SESSION_FIELDS, tokens
from starpulse.machine_engine.model.state_roles import StateRoles

#: The requests carried out before any lane is chosen: to the rules that choose one, none is pending.
CARRIED = frozenset(f"requests:{kind}" for kind in ("archive", "close", "freeze", "unfreeze", "move"))
#: The fields several rules of a lane test beside their own, so no one move is theirs to refuse.
_SHARED = frozenset(("unblocked", "question", "dependency_finished", "open_turn"))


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
    """Whether the task keeps its lane whatever its rules say: it is frozen, or was placed by hand and its facts have not
    changed since. `placed` and `now` are `[lane, digest of the facts, the newest event's dispatch time or None]`; a later
    event that is no dispatch changes nothing, a new dispatch ends the placement."""
    if agent.get("frozen"):
        return True
    return bool(placed) and list(placed[:2]) == list(now[:2]) and now[2] in (None, placed[2])


def present(fact: str) -> frozenset[str]:
    """The fields the watched `fact` tests as present, a running turn aside."""
    return frozenset(each for each in tokens(fact) if not each.startswith("!") and each != "open_turn")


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
    work_out: Callable[[str], Held],
    holds: Callable[[str, Callable[[str], Held]], tuple[Held, Any] | None],
    target_of: Callable[[str], str | None],
    may_move: Callable[[str, str, Any], bool],
) -> Pick | None:
    """The one fact `lane` watches that holds and may move the task, else None: it keeps its lane.

    `work_out` answers a field and `holds` a fact, given how to read a field. A field whose own move the board refuses now
    (`may_move`, given the move's words) reads as unset, so a rule that gives way to it holds instead. No move to Needs
    attention is made while a turn is open."""
    facts = [fact for fact in watches if not tokens(fact) & SESSION_FIELDS and not present(fact) & CARRIED]
    allowed: dict[str, bool] = {}
    worked: dict[str, Held] = {}

    def may(fact: str, words: Any) -> bool:
        if fact not in allowed:
            target = target_of(fact)
            allowed[fact] = target is None or target == lane or may_move(fact, target, words)
        return allowed[fact]

    def refused(field: str) -> bool:
        # only a rule that holds has a move to refuse
        own = [(fact, held) for fact in facts if field in present(fact) and (held := holds(fact, read)) is not None]
        return any(not may(fact, held[0] and held[0][1]) for fact, held in own)

    def read(field: str) -> Held:
        if field not in worked:
            held = None if field in CARRIED else work_out(field)
            worked[field] = held  # what the field's own rules are judged by
            if held is not None and field not in _SHARED and refused(field):
                worked[field] = None
        return worked[field]

    for fact in facts:
        if (held := holds(fact, read)) is None:
            continue
        target = target_of(fact)
        if target == lane or (target == roles.attention and turn_open):
            continue
        if may(fact, held[0] and held[0][1]):
            return Pick(fact, target, held)
    return None
