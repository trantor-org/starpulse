"""The Review level's view query: the Review state's sun and a labelled line for each way a task enters or leaves it.

A task in Review only ever waits on its pull request, so the level has no station: only the sun, its tasks as still dots,
and the Board machine's moves in and out. The lines are laid out in sky units on a reference sky, as the Board's states are;
the page puts the far end of each on the edge of its canvas."""

from collections.abc import Mapping
from typing import Any

WIDTH, HEIGHT = 940, 900
SUN = (WIDTH / 2, 580.0)
SUN_R = 72
#: Why a task leaves Review by each Board event, in the order the lines draw. An event the machine lacks is left out.
CAUSES = {
    "MERGED": "merged",
    "SEND_BACK": "checks red, conflicting, draft, review fix",
    "PR_CLOSED_UNMERGED": "closed unmerged",
    "DEMOTE": "queue drop",
}
#: Where each line docks on the sun and how it bends: the way in, then the places of the ways out as they come.
_IN = (-1, 600, (-SUN_R - 16, 10), -0.06)
_OUT = ((1, 600, (SUN_R + 16, 6), 0.06), (-1, 820, (-20, SUN_R + 14), -0.12), (1, 820, (20, SUN_R + 14), 0.12))


def _line(slot: tuple[Any, ...], state: str, label: str, events: list[str], *, into: bool) -> dict[str, Any]:
    side, y, (dx, dy), bend = slot
    return {
        "state": state,
        "label": label,
        "events": events,
        "into": into,
        "side": side,
        "dock": {"x": SUN[0] + dx, "y": SUN[1] + dy},
        "y": y,
        "bend": bend,
    }


def review_level(board: Mapping[str, Any], review: str | None, working: str | None) -> dict[str, Any] | None:
    """The Review level of the Board machine `board`, none where it has no Review state."""
    if review is None:
        return None
    names = {state["id"]: state["name"] for state in board["states"]}
    moves = board["transitions"]
    lines = []
    entering = [t["event"] for t in moves if t["source"] == working and t["target"] == review]
    if entering and working:
        lines.append(_line(_IN, working, names[working], entering, into=True))
    left: dict[str, list[str]] = {}
    for event in CAUSES:
        for target in dict.fromkeys(t["target"] for t in moves if t["source"] == review and t["event"] == event):
            if target != review:
                left.setdefault(target, []).append(event)
    # the four events reach three states, one place each; a fourth state would have none and is left out
    for slot, (target, events) in zip(_OUT, left.items(), strict=False):
        causes = ", ".join(CAUSES[event] for event in events)
        lines.append(_line(slot, target, f"{names[target]} · {causes}", events, into=False))
    sun = {
        "x": SUN[0],
        "y": SUN[1],
        "r": SUN_R,
        "lines": [
            {"text": names[review], "size": 14, "y": -2, "sub": False},
            {"text": "0", "size": 11, "y": 15, "sub": True},
        ],
    }
    return {"state": review, "width": WIDTH, "height": HEIGHT, "sun": sun, "lines": lines}
