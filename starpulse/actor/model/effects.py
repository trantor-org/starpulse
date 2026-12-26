"""The effects of a task actor move, by name: what the one write carries out once the move lands.

A move's effects follow from the lane it leaves, the fact that makes it and the lane it enters; the write runs the names
it is given and knows no lane.
"""

from starpulse.machine_engine.model.state_roles import StateRoles

__all__ = [
    "CLOSE_MILESTONE", "COMMENT", "DROP_DEPENDENCIES", "KNOWN", "PIN_ASSIGNEE", "RELEASE_HOLDER", "REQUEST_START",
    "TELL_HOLDER", "effects_of", "refusal_is_told",
]  # fmt: skip

COMMENT = "comment"
DROP_DEPENDENCIES = "drop_dependencies"
RELEASE_HOLDER = "release_holder"
REQUEST_START = "request_start"
TELL_HOLDER = "tell_holder"
CLOSE_MILESTONE = "close_milestone"
PIN_ASSIGNEE = "pin_assignee"
#: The names an effect may take, in the order a move lists them.
KNOWN = (COMMENT, DROP_DEPENDENCIES, RELEASE_HOLDER, REQUEST_START, TELL_HOLDER, CLOSE_MILESTONE, PIN_ASSIGNEE)
_TELLS = ("answer_recorded", "operator_pushback")
_RELEASED_INTO = ("ready", "review", "working")


def effects_of(roles: StateRoles, source: str, fact: str, target: str) -> tuple[str, ...]:
    """The effects of the move of `fact` from lane `source` to lane `target`, in `KNOWN` order; none when the task
    keeps its lane."""
    if target == source:
        return ()
    if fact == "session_dispatched":
        return (COMMENT, PIN_ASSIGNEE)  # the dispatch pins the session in the move's own write and tells no holder
    effects = {COMMENT}
    working, parked = roles.has("working", target), source == roles.waiting
    if fact.startswith("deps_done"):
        effects.add(DROP_DEPENDENCIES)
    if parked and any(roles.has(role, target) for role in _RELEASED_INTO):
        effects.add(RELEASE_HOLDER)
    if fact == "move_requested" and working and not parked:
        effects.add(REQUEST_START)
    if fact in _TELLS or (working and not parked):
        effects.add(TELL_HOLDER)
    if roles.has("done", target):
        effects.add(CLOSE_MILESTONE)
    return tuple(sorted(effects, key=KNOWN.index))


def refusal_is_told(roles: StateRoles, source: str, target: str) -> bool:
    """Whether a rule's refusal of the move from lane `source` to lane `target` is told to the live holder, who keeps
    the task, in place of being a fault."""
    return (source, target) == (roles.working, roles.review)
