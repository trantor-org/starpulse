"""Which rules of the governing policies could move one task at once, as the Board crate judges it for a policy write:
one moment raises both hooks, a board state has a move for both events, and their conditions can hold together."""

import json
from collections.abc import Iterable, Mapping
from typing import Any, NamedTuple

import _starpulse_board

from starpulse.actor.model.lane_order import OWN_MOVES
from starpulse.contracts.api.dto.policy_definition import ONE_RECORD_SUBJECTS

__all__ = ["Pair", "overlaps"]


class Pair(NamedTuple):
    """Two rules that could move one task at once, each as `(policy, binding)`; `certain` is False where their tests
    cannot be compared."""

    rules: tuple[tuple[str, str], tuple[str, str]]
    certain: bool

    def __str__(self) -> str:
        said = "overlap" if self.certain else "possibly overlap"
        first, second = (f"{policy}/{binding}" for policy, binding in self.rules)
        return f"{first} and {second} {said}"


def overlaps(policies: Iterable[Mapping[str, Any]], board: Mapping[str, Any] | None) -> list[Pair]:
    """Each pair of rules among the `policies` that are on which could move one task at once on the `board` machine's
    document, in the order the rules are listed."""
    found = _starpulse_board.policy_overlaps(
        json.dumps(list(policies)), json.dumps(board), list(ONE_RECORD_SUBJECTS), json.dumps(OWN_MOVES)
    )
    return [
        Pair(
            (
                (each["first"]["policy"], each["first"]["binding"]),
                (each["second"]["policy"], each["second"]["binding"]),
            ),
            each["certain"],
        )
        for each in json.loads(found)
    ]
