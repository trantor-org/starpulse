"""Which rules of the governing policies could move one task at once: one moment raises both hooks, a board state has a
move for both events, and their conditions can hold together."""

import json
from collections.abc import Iterable, Iterator, Mapping
from itertools import combinations
from typing import Any, NamedTuple

from _starpulse_machines import overlap

from starpulse.actor.model.lane_order import EVENTS
from starpulse.contracts.api.dto.policy_definition import ONE_RECORD_SUBJECTS
from starpulse.machine_engine.model.compiled import sources_of
from starpulse.pulls.model.hooks import BOARD

__all__ = ["Mover", "Pair", "overlaps"]


class Mover(NamedTuple):
    """A rule of a policy that is on which moves a task: its action posts a board event."""

    policy: str
    binding: str
    hook: Mapping[str, Any]
    condition: Mapping[str, Any]
    event: str


class Pair(NamedTuple):
    """Two rules that could move one task at once; `certain` is False where their tests cannot be compared."""

    first: Mover
    second: Mover
    certain: bool

    @property
    def rules(self) -> tuple[tuple[str, str], tuple[str, str]]:
        """Each rule as `(policy, binding)`."""
        return (self.first.policy, self.first.binding), (self.second.policy, self.second.binding)

    def __str__(self) -> str:
        said = "overlap" if self.certain else "possibly overlap"
        first, second = (f"{each.policy}/{each.binding}" for each in (self.first, self.second))
        return f"{first} and {second} {said}"


def _only_words(hook: Mapping[str, Any], action: Mapping[str, Any]) -> bool:
    """Whether a rule only words a move the task actor's lane order makes by itself, so it adds no move."""
    return (
        hook["point"] == "condition"
        and bool(action.get("ask") or action.get("reason"))
        and action["event"] in EVENTS.get(hook.get("fact", ""), {}).values()
    )


def _movers(policies: Iterable[Mapping[str, Any]]) -> Iterator[Mover]:
    for policy in policies:
        for binding in policy["bindings"] if policy["on"] else ():
            action = binding.get("action") or {}
            moves = (action.get("kind"), action.get("machine")) == ("post_event", BOARD)
            if moves and not _only_words(binding["hook"], action):
                condition = binding.get("condition") or {"all": []}
                yield Mover(policy["name"], binding["name"], binding["hook"], condition, action["event"])


def _sources(board: Mapping[str, Any], event: str) -> set[str]:
    """The states `board` draws a move for `event` out of."""
    return {state for row in board["events"].get(event) or [] for state in sources_of(row)}


def _one_moment(one: Mapping[str, Any], other: Mapping[str, Any]) -> bool:
    """Whether one moment can raise a hook point both `one` and `other` match, or one edit raise both."""
    if one["point"] != other["point"]:
        return False
    if one["point"] == "condition":
        return one["lane"] == other["lane"]
    if one["point"] == "task_change" and one["field"] != other["field"]:
        # one edit changes several fields; a failed action is a moment of its own
        return "failed_action" not in (one["field"], other["field"])
    return all(one[key] == other[key] for key in one.keys() & other.keys())


def _together(one: Mover, other: Mover, board: Mapping[str, Any] | None) -> bool | None:
    """None where the two cannot move one task at once, else whether they certainly can."""
    if not _one_moment(one.hook, other.hook):
        return None
    hooks = {**one.hook, **other.hook}
    # two facts of one lane may hold together, and nothing compares their names
    comparable = one.hook.get("fact") == other.hook.get("fact")
    first = one.condition
    if board is not None:
        states = _sources(board, one.event) & _sources(board, other.event)
        if hooks["point"] == "condition":
            states &= {hooks["lane"]}
        elif hooks.get("machine") == BOARD and "to" in hooks:  # the move that raises it leaves the task there
            states &= {hooks["to"]}
        if not states:
            return None
        first = {"all": [first, {"subject": "task", "field": "status", "op": "in", "value": sorted(states)}]}
    try:
        found = overlap(json.dumps(first), json.dumps(other.condition), ONE_RECORD_SUBJECTS)
    except ValueError:  # a stored condition that does not compile never runs
        return None
    return None if found is None else found and comparable


def overlaps(policies: Iterable[Mapping[str, Any]], board: Mapping[str, Any] | None) -> list[Pair]:
    """Each pair of rules among the `policies` that are on which could move one task at once on the `board` machine's
    document, in the order the rules are listed."""
    return [
        Pair(one, other, certain)
        for one, other in combinations(_movers(policies), 2)
        if (certain := _together(one, other, board)) is not None
    ]
