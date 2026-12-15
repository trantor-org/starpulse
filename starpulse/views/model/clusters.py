"""The Clusters view query: the open tasks that link to one another, folded into sectors of connected work, each task nested
under the blocker it waits on."""

from collections import Counter, defaultdict
from collections.abc import Collection, Iterable, Mapping, Sequence
from typing import Any

from starpulse.views.model.view_queries import id_order


def _reach(start: str, edges: Mapping[str, Collection[str]]) -> set[str]:
    seen: set[str] = set()
    pending = [start]
    while pending:
        for found in edges.get(pending.pop(), ()):
            if found not in seen:
                seen.add(found)
                pending.append(found)
    seen.discard(start)
    return seen


def _cut_cycles(parent: dict[str, str], order: Iterable[str]) -> None:
    """Drop the lowest id's parent in each cycle of `parent`, so every chain of parents ends at a root."""
    settled: set[str] = set()
    for start in order:
        path: list[str] = []
        task = start
        while task in parent and task not in settled:
            if task in path:
                del parent[min(path[path.index(task) :], key=id_order)]
                break
            path.append(task)
            task = parent[task]
        settled.update(path)


def _ranking(cells: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    held = sorted((cell for cell in cells if cell["held"]), key=lambda cell: (-cell["held"], id_order(cell["id"])))
    return [{"id": cell["id"], "held": cell["held"]} for cell in held]


def fold_clusters(
    tasks: Sequence[Mapping[str, Any]], lanes: Mapping[str, str], closed: Collection[str]
) -> dict[str, Any]:
    """The Clusters View model of the Task Summaries `tasks`: the `open` tasks (those not in a `closed` state), the
    `linked` ones among them, the Biggest `blockers` of the board and the `sectors`.

    A task is linked when it waits on or is waited on by another open task but a retro; a Done dependency, a retro's
    gate and a task no listed task names (archived) draw none. Each linked task is placed once, under the blocker
    holding the most tasks (the lowest id on a tie), the other blockers listed as `alternates`; a cycle is cut at the
    lowest id's parent. A sector is the linked tasks that connect through any link: named by the milestone more than
    half of them share, else its largest root, and `incident` when it holds the owner of an incident a task is parked on.
    `lanes` labels each state."""
    cards = {task["id"]: task for task in tasks if task["state"] not in closed}
    drawn = {task for task, card in cards.items() if card["type"] != "retro"}
    blockers: dict[str, set[str]] = defaultdict(set)
    waiters: dict[str, set[str]] = defaultdict(set)
    owners: set[str] = set()
    for task in drawn:
        for link in cards[task]["dependencies"]:
            owner = (link.get("task") or {}).get("id")
            if link["kind"] in ("TASK", "INCIDENT") and owner is not None and owner in drawn and owner != task:
                blockers[task].add(owner)
                waiters[owner].add(task)
                if link["kind"] == "INCIDENT":
                    owners.add(owner)
    linked = sorted({*blockers, *waiters}, key=id_order)
    below = {task: _reach(task, waiters) for task in linked}
    above = {task: _reach(task, blockers) for task in linked}
    parent = {
        task: min(held, key=lambda found: (-len(below[found]), id_order(found))) for task, held in blockers.items()
    }
    _cut_cycles(parent, linked)
    children: dict[str, list[str]] = defaultdict(list)
    for task, found in parent.items():
        children[found].append(task)
    inside: dict[str, list[dict[str, Any]]] = {}

    def cell(task: str) -> dict[str, Any]:
        held = sorted(
            (cell(child) for child in children[task]), key=lambda found: (-found["count"], id_order(found["id"]))
        )
        card = cards[task]
        placed: dict[str, Any] = {
            "id": task,
            "title": card["title"],
            "state": card["state"],
            "lane": lanes.get(card["state"], card["state"]),
            "type": card["type"],
            "milestone": card.get("milestone") or None,
            "count": 1 + sum(found["count"] for found in held),
            "held": sum(found["count"] for found in held),
            "heldDirect": len(held),
            "waitsOn": sorted(blockers[task], key=id_order),
            "drawnUnder": parent.get(task),
            "alternates": sorted(blockers[task] - {parent.get(task, "")}, key=id_order),
            "upstream": sorted(above[task], key=id_order),
            "downstream": sorted(below[task], key=id_order),
            "children": held,
        }
        inside[task] = [placed, *(found for child in held for found in inside[child["id"]])]
        placed["blockers"] = _ranking(inside[task]) if held else []
        return placed

    cells = {task: cell(task) for task in linked if task not in parent}
    near = {task: blockers[task] | waiters[task] for task in linked}
    sectors: list[dict[str, Any]] = []
    for members in {frozenset({task, *_reach(task, near)}) for task in linked}:
        roots = sorted(
            (cells[task] for task in members if task in cells),
            key=lambda found: (-found["count"], id_order(found["id"])),
        )
        milestone, shared = Counter(cards[task].get("milestone") for task in members).most_common(1)[0]
        sectors.append(
            {
                "id": roots[0]["id"],
                "name": milestone if milestone and shared * 2 > len(members) else roots[0]["id"],
                "count": len(members),
                "incident": not owners.isdisjoint(members),
                "blockers": _ranking(found for root in roots for found in inside[root["id"]]),
                "roots": roots,
            }
        )
    sectors.sort(key=lambda sector: (-sector["count"], id_order(sector["id"])))
    return {
        "open": len(cards),
        "linked": len(linked),
        "blockers": _ranking(found for root in cells for found in inside[root]),
        "sectors": sectors,
    }
