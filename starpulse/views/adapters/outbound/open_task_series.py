"""The per-task gauges Backlog's task tables read: one series per open task, labelled `task` and `lane` as
`starpulse_alert_owner_task` is, so the set is the open board and a task entering Done or Archived leaves it (the Session
Analytics ADR allows a task-id label on a bounded live set).

`starpulse_board_task_info{task,lane,title,gate,held_by_person,waiting_on}` is 1 and names each task; the rest are numbers
a table joins to it on `task`: `_wait_seconds` in its lane, `_age_seconds` since it first entered the working lane,
`_waiting_depth` of a Waiting task, `_open_dependencies` and `_dead_dependencies` of a Waiting task gated on
dependencies, `_downstream_points` of an attention task (its longest chain of open dependents, in size points, 3 when
unsized), `_waiting_behind` and `_deepest_chain` of a root holding Waiting work, and the moves `_backward_moves` and
`_rework_moves` of the trailing `WINDOW_S` with the `_sessions` ever pinned. Two series name no task: `park_sources`
adds `starpulse_board_needs_attention_tasks{source}` and `open_asks` adds `starpulse_board_open_asks`."""

from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from typing import Any

from starpulse.board.adapters.alert_owner_metrics import escape_label
from starpulse.views.adapters.outbound.board_flow import waiting_depths

__all__ = ["WINDOW_S", "exposition", "open_asks", "park_sources"]

WINDOW_S = 30 * 86400
_UNSIZED_POINTS = 3
_PREFIX = "starpulse_board_task_"


def _below(dependents: Mapping[str, list[str]], weight: Callable[[str], int]) -> Callable[[str], int]:
    """The heaviest chain of open dependents under a task, a dependency cycle cut where it returns."""
    memo: dict[str, int] = {}
    walking: set[str] = set()

    def below(task: str) -> int:
        if task in memo:
            return memo[task]
        if task in walking:
            return 0
        walking.add(task)
        memo[task] = max((weight(found) + below(found) for found in dependents[task]), default=0)
        walking.discard(task)
        return memo[task]

    return below


def _reach(dependents: Mapping[str, list[str]], root: str) -> set[str]:
    seen: set[str] = set()
    pending = list(dependents[root])
    while pending:
        if (task := pending.pop()) not in seen:
            seen.add(task)
            pending.extend(dependents[task])
    return seen - {root}


def _moves(path: Iterable[Mapping[str, Any]], roles: Any, since: float) -> tuple[int, int]:
    """The backward moves (to an earlier lane of the machine) and the send-backs (out of Review to work or Ready, out of
    Done to an open lane) a lane path made since `since`; a lane the machine does not list is never counted."""
    order = {state: rank for rank, state in enumerate(roles.roles)}
    backward = rework = 0
    for step in path:
        if step["at"] < since or step["from"] is None:
            continue
        before, after = roles.key_of(step["from"]), roles.key_of(step["to"])
        backward += before in order and after in order and order[after] < order[before]
        rework += (before == roles.meant("review") and after in (roles.meant("working"), roles.meant("ready"))) or (
            before == roles.resting_end and after not in (roles.resting_end, roles.final)
        )
    return backward, rework


def _waiting_on(card: Mapping[str, Any], states: Mapping[str, str], dead: Callable[[str], bool]) -> str:
    if not card["dependencies"]:
        return "Start Criteria: read the task"
    return ", ".join(f"{dep} {states.get(dep) or ('gone' if dead(dep) else 'done')}" for dep in card["dependencies"])


def exposition(
    cards: Collection[Mapping[str, Any]],
    roles: Any,
    dead: Callable[[str], bool],
    now: float,
    paths: Mapping[str, list[dict]],
    sessions: Mapping[str, Collection[Any]],
) -> str:
    """The gauges of the open `cards` at `now`; `paths` are their lane paths and `sessions` the sessions pinned to each, and
    `dead` says whether a dependency outside `cards` never reaches Done."""
    open_cards = [card for card in cards if card["state"] not in (roles.resting_end, roles.final)]
    ids = {card["id"] for card in open_cards}
    states = {card["id"]: card["state"] for card in open_cards}
    dependents: dict[str, list[str]] = {task: [] for task in ids}
    for card in open_cards:
        for dep in card["dependencies"]:
            if dep in ids:
                dependents[dep].append(card["id"])
    points = {card["id"]: card.get("size") or _UNSIZED_POINTS for card in open_cards}
    points_below, chain_below = _below(dependents, points.__getitem__), _below(dependents, lambda _: 1)
    waiting = roles.meant("waiting")
    depths = waiting_depths(open_cards, waiting)
    since = now - WINDOW_S
    families: dict[str, list[tuple[Mapping[str, Any], float]]] = {name: [] for name in _HELP}
    for card in open_cards:
        task, lane, deps = card["id"], card["state"], card["dependencies"]
        gated = lane == waiting and bool(deps)
        path = paths.get(task, [])
        started = next((step["at"] for step in path if roles.key_of(step["to"]) == roles.meant("working")), None)
        backward, rework = _moves(path, roles, since)
        reach = {found for found in _reach(dependents, task) if states[found] == waiting}
        holds = bool(reach) and not any(dep in ids for dep in deps)
        measured = {
            "wait_seconds": int(now - card["entered"]),
            "age_seconds": None if started is None else int(now - started),
            "waiting_depth": depths.get(task),
            "open_dependencies": sum(dep in ids for dep in deps) if gated else None,
            "dead_dependencies": sum(dep not in ids and dead(dep) for dep in deps) if gated else None,
            "downstream_points": points_below(task) if lane == roles.meant("attention") else None,
            "waiting_behind": len(reach) if holds else None,
            "deepest_chain": chain_below(task) if holds else None,
            "backward_moves": backward,
            "rework_moves": rework,
            "sessions": len(sessions.get(task, ())),
        }
        for name, value in {"info": 1, **measured}.items():
            if value is not None:
                families[name].append((card, value))
    lines: list[str] = []
    for name, found in families.items():
        lines += [f"# HELP {_PREFIX}{name} {_HELP[name]}", f"# TYPE {_PREFIX}{name} gauge"]
        for card, value in found:
            labels = f'task="{escape_label(card["id"])}",lane="{escape_label(card["state"])}"'
            if name == "info":
                assignee = card.get("assignee") or ""
                gate = "dependencies" if card["dependencies"] else "criteria"
                person = str(bool(assignee)).lower()
                waiting_on = escape_label(_waiting_on(card, states, dead))
                labels += (
                    f',title="{escape_label(card["title"])}",gate="{gate}",held_by_person="{person}",'
                    f'waiting_on="{waiting_on}"'
                )
            lines.append(f"{_PREFIX}{name}{{{labels}}} {value}")
    return "\n".join([*lines, ""])


_HELP = {
    "info": "Each open task, 1, with its title, the gate it waits behind, whether a person holds it and what it waits on.",
    "wait_seconds": "Seconds an open task has been in its lane.",
    "age_seconds": "Seconds since an open task first entered the working lane.",
    "waiting_depth": "Open dependencies between a Waiting task and a root.",
    "open_dependencies": "Dependencies a Waiting task still waits on.",
    "dead_dependencies": "Dependencies of a Waiting task that are missing, so never Done.",
    "downstream_points": "Size points of the longest chain of open tasks waiting on an attention task.",
    "waiting_behind": "Waiting tasks behind an open task with no open dependency.",
    "deepest_chain": "Open dependents in the longest chain behind an open task with no open dependency.",
    "backward_moves": "Moves to an earlier lane of a task in the trailing 30 days.",
    "rework_moves": "Send-backs out of Review or Done of a task in the trailing 30 days.",
    "sessions": "Sessions ever pinned to an open task.",
}


_PARK_SOURCES = ("release_refused", "park_operator", "waiting_sle", "qa_round_limit", "other")


def _park_source(step: Mapping[str, Any], roles: Any) -> str:
    """What parked a task, from the lane its latest move into attention left and who made it: the task actor out of
    Waiting is the retired release refusal, a `waiting-overdue` writer the SLE, the task actor out of working the QA round
    limit and anyone else out of working an operator's park."""
    left, by = roles.key_of(step["from"]), step.get("by") or ""
    if left == roles.meant("waiting"):
        if by == "starpulse/task-actor":
            return "release_refused"
        return "waiting_sle" if by.endswith("/waiting-overdue") else "other"
    if left == roles.meant("working"):
        return "qa_round_limit" if by == "starpulse/task-actor" else "park_operator"
    return "other"


def open_asks(cards: Collection[Mapping[str, Any]], roles: Any) -> str:
    """`starpulse_board_open_asks`: the open tasks whose stored operator ask is set, 0 when none."""
    held = sum(bool(card.get("ask")) for card in cards if card["state"] not in (roles.resting_end, roles.final))
    return (
        "# HELP starpulse_board_open_asks Open tasks holding an operator ask.\n"
        "# TYPE starpulse_board_open_asks gauge\n"
        f"starpulse_board_open_asks {held}\n"
    )


def park_sources(
    cards: Collection[Mapping[str, Any]], roles: Any, paths: Mapping[str, Sequence[Mapping[str, Any]]]
) -> str:
    """`starpulse_board_needs_attention_tasks{source}`: the open tasks now in the attention lane by what parked them,
    from the latest move of each one's lane path into it; every source answers, 0 when none."""
    counts = dict.fromkeys(_PARK_SOURCES, 0)
    for card in cards:
        if card["state"] != roles.meant("attention"):
            continue
        parked = [step for step in paths.get(card["id"], []) if roles.key_of(step["to"]) == roles.meant("attention")]
        counts[_park_source(parked[-1], roles) if parked else "other"] += 1
    return "\n".join(
        [
            "# HELP starpulse_board_needs_attention_tasks Open tasks in the attention lane, by what parked them.",
            "# TYPE starpulse_board_needs_attention_tasks gauge",
            *(f'starpulse_board_needs_attention_tasks{{source="{source}"}} {n}' for source, n in counts.items()),
            "",
        ]
    )
