"""The effects of a task actor move, by name: what the one write carries out once the move lands.

A move's effects follow from the lane it leaves, the fact that makes it and the lane it enters; the write runs the names
it is given and knows no lane.
"""

from starpulse.board.model.bindings import tokens
from starpulse.contracts.values.state_values import Role
from starpulse.machine_engine.model.state_roles import StateRoles

__all__ = [
    "CLOSE_MILESTONE", "COMMENT", "DROP_DEPENDENCIES", "KNOWN", "PIN_ASSIGNEE", "RECORD_RELEASE", "REQUEST_START",
    "SEND_HELD", "TELL_HOLDER", "effects_of", "refusal_is_told",
]  # fmt: skip

COMMENT = "comment"
DROP_DEPENDENCIES = "drop_dependencies"
RECORD_RELEASE = "record_release"
REQUEST_START = "request_start"
TELL_HOLDER = "tell_holder"
CLOSE_MILESTONE = "close_milestone"
PIN_ASSIGNEE = "pin_assignee"
SEND_HELD = "send_held"
#: The names an effect may take, in the order a move lists them.
KNOWN = (
    COMMENT, DROP_DEPENDENCIES, RECORD_RELEASE, REQUEST_START, TELL_HOLDER, CLOSE_MILESTONE, PIN_ASSIGNEE, SEND_HELD,
)  # fmt: skip
#: The stored fields whose move is told to the holder whatever lane it enters.
_TELLS = frozenset(("unused_answer", "owed_criteria"))
_RELEASED_INTO = (Role.READY, Role.REVIEW, Role.WORKING)


def effects_of(roles: StateRoles, source: str, fact: str, target: str) -> tuple[str, ...]:
    """The effects of the move of `fact` from lane `source` to lane `target`, in `KNOWN` order; none when the task
    keeps its lane."""
    if target == source:
        return ()
    held = (SEND_HELD,) if source == roles.attention else ()
    if "dispatch_in" in tokens(fact):
        return (COMMENT, PIN_ASSIGNEE, *held)  # the dispatch pins the session in the move's own write, tells no holder
    effects = {COMMENT, *held}
    working, parked = roles.has(Role.WORKING, target), source == roles.waiting
    reads = tokens(fact)
    if "unblocked" in reads:
        effects.add(DROP_DEPENDENCIES)
    if parked and any(roles.has(role, target) for role in _RELEASED_INTO):
        effects.add(RECORD_RELEASE)
    if "requests:move" in reads and working and not parked:
        effects.add(REQUEST_START)
    if reads & _TELLS or (working and not parked):
        effects.add(TELL_HOLDER)
    if roles.has(Role.DONE, target):
        effects.add(CLOSE_MILESTONE)
    return tuple(sorted(effects, key=KNOWN.index))


def refusal_is_told(roles: StateRoles, source: str, target: str) -> bool:
    """Whether a rule's refusal of the move from lane `source` to lane `target` is told to the live holder, who keeps
    the task, in place of being a fault."""
    return (source, target) == (roles.working, roles.review)
