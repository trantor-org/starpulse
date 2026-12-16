"""The Kanban's derived values: what the page used to work out from the Cards it held, built once by the server."""

from collections import Counter
from collections.abc import Mapping, Sequence
from typing import Any

from starpulse.views.model.view_queries import Card, id_order, milestone_order


def kanban_derived(cards: Sequence[Card], roles: Mapping[str, Any], finished: Mapping[str, int]) -> dict[str, Any]:
    """The Waiting stacks, the Waiting tasks each task holds, the tasks every Waiting chain ends at, the milestone
    outline, the filter menus' options and the Waiting blockers in other milestones of `cards`; `finished` is each
    milestone's count of tasks the Board no longer lists."""
    done, waiting, lanes = roles.get("done"), roles.get("waiting"), roles.get("lanes") or []
    open_ids = {card["id"] for card in cards if card["state"] != done}
    needs = {card["id"]: [dep for dep in _deps(card) if dep in open_ids] for card in cards}
    held_by: dict[str, list[str]] = {}
    for card in cards:
        if card["state"] == waiting:
            for dep in needs[card["id"]]:
                held_by.setdefault(dep, []).append(card["id"])
    holds = {task: len(_reach(task, held_by)) for task in held_by}
    ends = [
        card["id"] for card in cards if holds.get(card["id"]) and not (card["state"] == waiting and needs[card["id"]])
    ]
    drawn = [card for card in cards if card["state"] in lanes]
    waiters = [card for card in cards if card["state"] == waiting]
    return {
        "stacks": [stack for bucket in _buckets(waiters).values() for stack in _stacks(bucket)],
        "holds": holds,
        "holders": [
            {"id": task, "holds": holds[task]} for task in sorted(ends, key=lambda t: (-holds[t], id_order(t)))
        ],
        "outline": _outline(cards, done, finished),
        "options": {
            "assignees": _counted(
                drawn, lambda card: card.get("assignee", ""), "value", lambda o: (o[0] == "", -o[1], o[0])
            ),
            "milestones": _counted(
                drawn, lambda card: card.get("milestone") or "", "value", lambda o: -milestone_order(o[0])
            ),
            "labels": _labels(drawn),
        },
        "cross": _cross(waiters),
    }


def _deps(card: Card) -> list[str]:
    """The tasks `card` waits on, a dependency on one criterion of a task left out."""
    return [
        dep["task"]["key"] for dep in card.get("dependencies", ()) if dep.get("task") and dep.get("criterion") is None
    ]


def _reach(task: str, held_by: Mapping[str, list[str]]) -> set[str]:
    seen: set[str] = set()
    todo = [task]
    while todo:
        for found in held_by.get(todo.pop(), ()):
            if found != task and found not in seen:
                seen.add(found)
                todo.append(found)
    return seen


def _buckets(cards: Sequence[Card]) -> dict[str, list[Card]]:
    buckets: dict[str, list[Card]] = {}
    for card in cards:
        buckets.setdefault(card.get("milestone") or "", []).append(card)
    return buckets


def _stacks(bucket: Sequence[Card]) -> list[dict[str, Any]]:
    """A milestone's Waiting tasks folded under their first blocker: of the Waiting dependencies in the bucket, the one
    that unblocks first (lowest chain depth, then id). Only a stack of two or more is listed."""
    ids = {card["id"] for card in bucket}
    links = {card["id"]: [dep for dep in _deps(card) if dep != card["id"] and dep in ids] for card in bucket}
    depth: dict[str, int] = {}

    def depth_of(task: str, path: tuple[str, ...] = ()) -> int:
        if task in path:  # a cycle stops counting where it closes
            return 0
        if task not in depth:
            depth[task] = max([-1, *(depth_of(dep, (*path, task)) for dep in links[task])]) + 1
        return depth[task]

    def root_of(task: str, path: tuple[str, ...] = ()) -> str:
        first = None if task in path else min(links[task], key=lambda dep: (depth_of(dep), id_order(dep)), default=None)
        return task if first is None else root_of(first, (*path, task))

    roots = {task: root_of(task) for task in links}
    stacks = []
    for top in dict.fromkeys(roots.values()):
        members = sorted((task for task in links if roots[task] == top), key=lambda t: (depth_of(t), id_order(t)))
        if len(members) > 1:
            stacks.append(
                {"top": top, "members": members, "links": {task: links[task] for task in members if links[task]}}
            )
    return stacks


def _cross(waiters: Sequence[Card]) -> dict[str, list[str]]:
    """Each Waiting task's Waiting dependencies in other milestones: they cannot stack, so its card links to each."""
    milestone = {card["id"]: card.get("milestone") or "" for card in waiters}
    found = {
        card["id"]: [dep for dep in _deps(card) if milestone.get(dep, milestone[card["id"]]) != milestone[card["id"]]]
        for card in waiters
    }
    return {task: deps for task, deps in found.items() if deps}


def _outline(cards: Sequence[Card], done: str | None, finished: Mapping[str, int]) -> list[dict[str, Any]]:
    """The milestones with a task not Done, by milestone number. A finished task the Board no longer lists counts toward
    its milestone's done and total."""
    rows: dict[str, dict[str, Any]] = {}

    def count(milestone: str, is_done: bool, n: int = 1) -> None:
        row = rows.setdefault(milestone, {"milestone": milestone, "done": 0, "total": 0})
        row["total"] += n
        row["done"] += n if is_done else 0

    for card in cards:
        if card.get("milestone"):
            count(card["milestone"], card["state"] == done)
    for milestone, n in finished.items():
        if milestone and n > 0:
            count(milestone, True, n)
    return sorted(
        (row for row in rows.values() if row["done"] < row["total"]), key=lambda r: milestone_order(r["milestone"])
    )


def _counted(cards: Sequence[Card], of: Any, name: str, order: Any) -> list[dict[str, Any]]:
    counts = Counter(of(card) for card in cards)
    return [{name: value, "count": count} for value, count in sorted(counts.items(), key=order)]


def _labels(cards: Sequence[Card]) -> list[dict[str, Any]]:
    counts = Counter(label for card in cards for label in card.get("labels", ()))
    return [{"label": label, "count": count} for label, count in sorted(counts.items(), key=lambda o: (-o[1], o[0]))]
