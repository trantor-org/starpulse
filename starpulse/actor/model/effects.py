"""The effects a row of the task actor's table declares, by name: what the one write carries out once its move lands.

A row is a lane and the fact it waits on; its effects follow from the lane it leaves, the fact and the lane it enters.
`tests/fixtures/task_actor_table.txt` pins them row by row; the write runs the names it is given and knows no lane.
"""

from starpulse.machine_engine.model.state_roles import StateRoles

__all__ = [
    "CLEAR_ASSIGNEE", "CLOSE_MILESTONE", "COMMENT", "DROP_DEPENDENCIES", "END_SESSION", "ENQUEUE", "FREEZE", "KNOWN",
    "NUDGE", "PIN_ASSIGNEE", "RELEASE_HOLDER", "REQUEST_START", "RESUME", "TELL_HOLDER", "UNFREEZE", "effects_of",
]  # fmt: skip

COMMENT = "comment"
DROP_DEPENDENCIES = "drop_dependencies"
RELEASE_HOLDER = "release_holder"
REQUEST_START = "request_start"
TELL_HOLDER = "tell_holder"
CLOSE_MILESTONE = "close_milestone"
FREEZE = "freeze"
UNFREEZE = "unfreeze"
ENQUEUE = "enqueue"
CLEAR_ASSIGNEE = "clear_assignee"
PIN_ASSIGNEE = "pin_assignee"
NUDGE = "nudge"
END_SESSION = "end_session"
RESUME = "resume"
#: The names an effect may take, in the order a row lists them.
KNOWN = (
    COMMENT, DROP_DEPENDENCIES, RELEASE_HOLDER, REQUEST_START, TELL_HOLDER, CLOSE_MILESTONE, FREEZE, UNFREEZE, ENQUEUE,
    CLEAR_ASSIGNEE, PIN_ASSIGNEE, NUDGE, END_SESSION, RESUME,
)  # fmt: skip
#: What a row that keeps its lane does: the freeze facts carry out the request, a ready pull request is enqueued.
_STAYS = {
    "freeze_requested": FREEZE,
    "unfreeze_requested": UNFREEZE,
    "pr_ready": ENQUEUE,
    "session_ended": CLEAR_ASSIGNEE,
    "session_pinned": PIN_ASSIGNEE,
    "settled_idle": NUDGE,
    "session_lost": RESUME,
    "session_open": END_SESSION,
}
_TELLS = ("answer_recorded", "operator_pushback")
_RELEASED_INTO = ("ready", "review", "working")


def effects_of(roles: StateRoles, source: str, fact: str, target: str) -> tuple[str, ...]:
    """The effects of the move of `fact` from lane `source` to lane `target`, in `KNOWN` order. A fact that keeps its
    lane has the one of `_STAYS`, and a fact of neither kind has none, so a golden table row shows it."""
    if target == source:
        return (_STAYS[fact],) if fact in _STAYS else ()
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
