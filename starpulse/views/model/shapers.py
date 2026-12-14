"""The Shaper catalogue: the server-side step a Template names that turns a View's Tasks into its View model."""

import re
from collections.abc import Mapping, Sequence
from typing import Any

_MILESTONE = re.compile(r"^m-(\d+)")
_ID = re.compile(r"^(.*?)(\d+(?:\.\d+)*)$")

#: A Task's drawn fields, an empty one left out.
Card = Mapping[str, Any]


def _milestone_order(milestone: str | None) -> int:
    """The number in a key like `m-76`; none sorts below every one."""
    if not milestone:
        return -1
    found = _MILESTONE.match(milestone)
    return int(found[1]) if found else 0


def _entry_order(card: Card) -> tuple[float, str, list[int]]:
    """When the Card entered its lane, then its id by prefix and number, subtask numbers part by part."""
    found = _ID.match(card["id"])
    prefix, numbers = (found[1], [int(part) for part in found[2].split(".")]) if found else (card["id"], [])
    return card["entered"], prefix, numbers


def group_by_state(tasks: Sequence[Card], states: Sequence[tuple[str, str]]) -> tuple[list[dict], list[Card]]:
    """`tasks` as one column for each `(state, label)` of `states`, in that order, counting its Cards and stacking them by
    milestone (the newest milestone first, none last; in a stack the last entered first), and the Tasks no column draws."""
    held: dict[str, list[Card]] = {state: [] for state, _ in states}
    off: list[Card] = []
    for task in tasks:
        held.get(task["state"], off).append(task)
    columns = []
    for state, label in states:
        stacks: dict[str | None, list[Card]] = {}
        for card in sorted(held[state], key=_entry_order, reverse=True):
            stacks.setdefault(card.get("milestone"), []).append(card)
        columns.append(
            {
                "state": state,
                "label": label,
                "count": len(held[state]),
                "stacks": [
                    {"milestone": milestone, "cards": stacks[milestone]}
                    for milestone in sorted(stacks, key=_milestone_order, reverse=True)
                ],
            }
        )
    return columns, off


SHAPERS = {"group-by-state": group_by_state}
