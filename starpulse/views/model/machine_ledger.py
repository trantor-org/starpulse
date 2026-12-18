"""A machine's ledger: where each of its states sits on the Star Map's machine screen, in columns of breadth-first depth
from the initial state and rows above and below the main line, and the sides the state's name tries. It reads the
machine's states and transitions alone; the page scales it to its canvas."""

from collections.abc import Mapping
from functools import lru_cache
from typing import Any

type _Sides = tuple[str, str, str, str]


def machine_ledger(document: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """Each state of the machine `document` by id, with its `column`, its `row` (0 on the main line, below zero above
    it), how many states are `inColumn` and the `sides` in the order its name tries them."""
    states = {state: declared or {} for state, declared in document["states"].items()}
    rests = document.get("rests", ())
    moves = tuple(
        (source, move["to"])
        for rows in document["events"].values()
        for move in rows
        for source in ([move["from"]] if isinstance(move["from"], str) else move["from"])
    )
    finals = tuple(state for state, declared in states.items() if declared.get("final") or state in rests)
    initial = next(state for state, declared in states.items() if declared.get("initial"))
    return {
        state: {"column": column, "row": row, "inColumn": held, "sides": list(sides)}
        for state, column, row, held, sides in _placed(tuple(states), initial, finals, moves)
    }


@lru_cache(maxsize=256)
def _placed(
    states: tuple[str, ...], initial: str, finals: tuple[str, ...], moves: tuple[tuple[str, str], ...]
) -> tuple[tuple[str, int, int, int, _Sides], ...]:
    depth, parent, queue = {initial: 0}, dict[str, str](), [initial]
    for state in queue:
        for source, target in moves:
            if source == state and target not in depth:
                depth[target], parent[target] = depth[state] + 1, state
                queue.append(target)
    # a state nothing reaches takes a column of its own past the last
    deepest = max(depth.values())
    for state in states:
        if state not in depth:
            depth[state] = deepest = deepest + 1
    # the main line runs from the initial state to the deepest final one, or the deepest state where none is final
    step: str | None = max(finals or states, key=depth.__getitem__)
    main = {initial}
    while step is not None:
        main.add(step)
        step = parent.get(step)
    columns: dict[int, list[str]] = {}
    for state in states:
        columns.setdefault(depth[state], []).append(state)
    row: dict[str, int] = {}
    for column in columns.values():
        first = next((state for state in column if state in main), column[0])
        row[first] = 0
        for i, state in enumerate(other for other in column if other != first):
            row[state] = (1 if i % 2 else -1) * (i // 2 + 1)
    return tuple(
        (state, depth[state], row[state], held, _sides(depth[state], row[state], held))
        for state in states
        for held in (len(columns[depth[state]]),)
    )


def _sides(column: int, row: int, held: int) -> _Sides:
    # beside a column of three or more, away from the main line for a branch, alternating along it
    if held >= 3:
        return ("right", "left", "above", "below")
    if row < 0:
        return ("above", "right", "left", "below")
    if row > 0:
        return ("below", "right", "left", "above")
    return ("above", "below", "right", "left") if column % 2 else ("below", "above", "right", "left")
