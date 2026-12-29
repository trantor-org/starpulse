"""The board-flow series Backlog's aggregate panels read, from the lane stream and the open board, never a task id label.

The `signal-folds` worker follows `board:lanes` and counts each lane move when it is appended:
`starpulse_board_lane_moves_total`, `_created_total`, `_followups_total` (created with the `follow-up` label),
`_started_total` (a task's first entry into In Progress, once whatever skill its session loads), `_completed_total` (each
entry into Done, so a task finished again counts again), `_reopens_total` (Done back to an open lane) and
`_sendbacks_total` (Review back to work or Ready, by the `lane` entered). Each entry into Done also observes
`starpulse_board_cycle_seconds` (first In Progress to Done, none for a task never In Progress),
`_merge_latency_seconds` (last Review entry to Done, none without one), `_working_seconds` and `_lead_seconds` (first
lane entry to Done). Every series is served at 0 from the start. The durable consumer of the stream resumes where it stopped, so a move made
while the worker was down is counted, and a replacement worker's counts start at 0.

`open_tasks_exposition` counts the open board at the scrape: `starpulse_board_open_tasks{lane,held_by_person,
dependency_gated}`, the Waiting tasks by `depth` (open dependencies from a root) and the Waiting tasks whose dependency
can never be Done. `park_sources` adds `starpulse_board_needs_attention_tasks{source}` and `open_asks`
`starpulse_board_open_asks`. `runtime.workers.board_figures` draws these; the follower's process serves the counters
(`event_log.metrics.series`)."""

import math
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from itertools import zip_longest
from typing import Any

from prometheus_client import Counter, Histogram
from sqlalchemy.exc import OperationalError

from starpulse.contracts.values.state_values import Role
from starpulse.event_log.log import lane_events
from starpulse.event_log.log.event_log import Entry, EventLog
from starpulse.event_log.metrics import series
from starpulse.event_log.readers import readers
from starpulse.event_log.wakes.wake import StopEvent
from starpulse.history.adapters.outbound.history import HistoryStore

__all__ = ["BoardFlow", "open_asks", "open_tasks_exposition", "park_sources"]
FOLLOW_UP = "follow-up"

_SPANS = ("cycle", "merge_latency", "working", "lead")
_SECONDS = (60, 180, 300, 900, 1800, 3600, 7200, 14400, 28800, 57600, 86400, 172800, 345600, 604800, 1209600, 2592000)


class BoardFlow:
    def __init__(
        self,
        events: EventLog,
        history: HistoryStore,
        titled: Callable[[Collection[str]], Mapping[str, Mapping[str, Any]]],
        roles: Any,
    ) -> None:
        self._events, self._history, self._titled, self._roles = events, history, titled, roles
        self.registry = series.registry("board_flow")
        # every series is made here, at 0, so an increase over it sees the first event after a restart
        self._counters = {
            name: Counter(f"starpulse_board_{name}", help_, registry=self.registry)
            for name, help_ in (
                ("lane_moves", "Lane moves"),
                ("created", "Tasks created"),
                ("followups", "Tasks created with the follow-up label"),
                ("started", "Tasks entering In Progress for the first time"),
                ("completed", "Entries into Done"),
                ("reopens", "Moves from Done back to an open lane"),
            )
        }
        self._sendbacks = Counter(
            "starpulse_board_sendbacks",
            "Moves from Review back to work or Ready, by the lane entered",
            ["lane"],
            registry=self.registry,
        )
        for lane in filter(
            None, (roles.meant(Role.WORKING), roles.meant(Role.READY))
        ):  # a board may declare no state for a role
            self._sendbacks.labels(lane)
        self._spans = {
            name: Histogram(
                f"starpulse_board_{name}_seconds",
                f"Seconds of each task entering Done: {name.replace('_', ' ')}",
                buckets=_SECONDS,
                registry=self.registry,
            )
            for name in _SPANS
        }
        self._reader = events.read(readers.BOARD_FLOW, [lane_events.STREAM])

    def catch_up(self) -> None:
        """Count every move the log holds past what was read, then return."""
        self._reader.catch_up(self._handle)

    def follow(self, stop: StopEvent) -> None:
        """Count each move as it is appended, until `stop` is set."""
        self._reader.run(self._handle, stop, transient=(OperationalError,))

    def _handle(self, entry: Entry) -> None:
        task, lane, at = entry.fields["task"], entry.fields["lane"], entry.fields["time"]
        self._counters["lane_moves"].inc()
        path = self._history.lane_path(task)
        # the store keeps a time to the microsecond, the lane entry's `at` as the clock read it
        found = (i for i, step in enumerate(path) if math.isclose(step["at"], at, rel_tol=0, abs_tol=1e-5))
        index = next(found, None)
        if index is None:  # the history lags the log: the move is counted, what it closes is not
            return
        move, before = path[index], path[:index]
        roles = self._roles
        working, ready = roles.meant(Role.WORKING), roles.meant(Role.READY)
        if lane == working and not any(step["to"] == working for step in before):
            self._counters["started"].inc()
        if move["from"] is None:
            self._counters["created"].inc()
            if FOLLOW_UP in (self._titled({task}).get(task, {}).get("labels") or ()):
                self._counters["followups"].inc()
        elif move["from"] == roles.resting_end and lane not in (roles.resting_end, roles.final):
            self._counters["reopens"].inc()
        elif move["from"] == roles.meant(Role.REVIEW) and lane in (working, ready):
            self._sendbacks.labels(lane).inc()
        if lane == roles.resting_end:
            self._counters["completed"].inc()
            self._observe(at, path[0]["at"], before)

    def _observe(self, done: float, first: float, before: list[dict]) -> None:
        roles = self._roles
        started = [step["at"] for step in before if step["to"] == roles.meant(Role.WORKING)]
        reviewed = [step["at"] for step in before if step["to"] == roles.meant(Role.REVIEW)]
        stays = [
            (step["at"], after["at"] if after else done)
            for step, after in zip_longest(before, before[1:])
            if step["to"] == roles.meant(Role.WORKING)
        ]
        spans = {
            "cycle": done - started[0] if started else None,
            "merge_latency": done - reviewed[-1] if reviewed else None,
            "working": sum(end - begin for begin, end in stays),
            "lead": done - first,
        }
        for name, seconds in spans.items():
            if seconds is not None:
                self._spans[name].observe(seconds)


def waiting_depths(cards: Iterable[Mapping[str, Any]], waiting: str | None) -> dict[str, int]:
    """The depth of each Waiting card by id: the longest run of open dependencies down to a root, a card no root reaches (a
    dependency cycle) left out."""
    open_ids = {card["id"] for card in cards}
    needs = {card["id"]: [dep for dep in card["dependencies"] if dep in open_ids] for card in cards}
    # a card no root reaches is dropped before the walk, which would otherwise try every path through its cycle
    rooted = {task for task, deps in needs.items() if not deps}
    while more := {task for task, deps in needs.items() if task not in rooted and rooted.intersection(deps)}:
        rooted |= more
    depths: dict[str, int | None] = dict.fromkeys(needs.keys() - rooted)
    walking: set[str] = set()

    def depth(task: str) -> tuple[int | None, set[str]]:
        """The depth of `task`, and the walked cards a cycle below it came back to."""
        if task in depths:
            return depths[task], set()
        if task in walking:
            return None, {task}
        walking.add(task)
        below = [depth(dep) for dep in needs[task]]
        walking.discard(task)
        reached = [found for found, _ in below if found is not None]
        value = (1 + max(reached) if reached else None) if needs[task] else 0
        cut: set[str] = set().union(*(back for _, back in below))
        if not cut:  # a card on a cycle has a depth that depends on the path to it, so only the others are kept
            depths[task] = value
        return value, cut - {task}

    return {
        card["id"]: found for card in cards if card["state"] == waiting and (found := depth(card["id"])[0]) is not None
    }


def open_tasks_exposition(cards: Collection[Mapping[str, Any]], roles: Any, dead: Callable[[str], bool]) -> str:
    """The open board as exposition text: `cards` (the scheduler's open tasks) counted per lane by whether someone holds
    them and whether they wait on dependencies; the Waiting ones by depth, and those with a dependency outside `cards`
    that `dead` says never reaches Done."""
    open_cards = [card for card in cards if card["state"] not in (roles.resting_end, roles.final)]
    open_ids = {card["id"] for card in open_cards}
    held: dict[tuple[str, bool, bool], int] = {}
    for card in open_cards:
        key = (card["state"], bool(card.get("assignee")), bool(card["dependencies"]))
        held[key] = held.get(key, 0) + 1
    waiting = roles.meant(Role.WAITING)
    depths = list(waiting_depths(open_cards, waiting).values())
    stale = sum(
        card["state"] == waiting and any(dep not in open_ids and dead(dep) for dep in card["dependencies"])
        for card in open_cards
    )
    lines = [
        "# HELP starpulse_board_open_tasks Open tasks per lane, by whether a person holds them and whether they wait on dependencies.",
        "# TYPE starpulse_board_open_tasks gauge",
    ]
    lines += [
        f'starpulse_board_open_tasks{{lane="{lane}",held_by_person="{str(person).lower()}",dependency_gated="{str(gated).lower()}"}} {count}'
        for (lane, person, gated), count in sorted(held.items())
    ]
    lines += [
        "# HELP starpulse_board_waiting_depth_tasks Waiting tasks by the open dependencies between them and a root.",
        "# TYPE starpulse_board_waiting_depth_tasks gauge",
    ]
    lines += [
        f'starpulse_board_waiting_depth_tasks{{depth="{level}"}} {depths.count(level)}' for level in sorted(set(depths))
    ]
    lines += [
        "# HELP starpulse_board_waiting_depth_max The deepest run of open dependencies any Waiting task sits behind.",
        "# TYPE starpulse_board_waiting_depth_max gauge",
        f"starpulse_board_waiting_depth_max {max(depths, default=0)}",
        "# HELP starpulse_board_stale_waiting_tasks Waiting tasks with a dependency that is missing, so never Done.",
        "# TYPE starpulse_board_stale_waiting_tasks gauge",
        f"starpulse_board_stale_waiting_tasks {stale}",
        "",
    ]
    return "\n".join(lines)


_PARK_SOURCES = ("release_refused", "park_operator", "waiting_sle", "qa_round_limit", "other")


def _park_source(step: Mapping[str, Any], roles: Any) -> str:
    """What parked a task, from the lane its latest move into attention left and who made it: the task actor out of
    Waiting is the retired release refusal, a `waiting-overdue` writer the SLE, the task actor out of working the QA round
    limit and anyone else out of working an operator's park."""
    left, by = roles.key_of(step["from"]), step.get("by") or ""
    if left == roles.meant(Role.WAITING):
        if by == "starpulse/task-actor":
            return "release_refused"
        return "waiting_sle" if by.endswith("/waiting-overdue") else "other"
    if left == roles.meant(Role.WORKING):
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
        if card["state"] != roles.meant(Role.ATTENTION):
            continue
        parked = [step for step in paths.get(card["id"], []) if roles.key_of(step["to"]) == roles.meant(Role.ATTENTION)]
        counts[_park_source(parked[-1], roles) if parked else "other"] += 1
    return "\n".join(
        [
            "# HELP starpulse_board_needs_attention_tasks Open tasks in the attention lane, by what parked them.",
            "# TYPE starpulse_board_needs_attention_tasks gauge",
            *(f'starpulse_board_needs_attention_tasks{{source="{source}"}} {n}' for source, n in counts.items()),
            "",
        ]
    )
