"""The board-flow series Backlog's aggregate panels read, from the lane stream and the open board, never a task id label.

The `signal-folds` worker follows `board:lanes` and counts each lane move when it is appended, by `lane` entered, task
`type`, `kind` and `size` (`(none)` for a task without one): `starpulse_board_lane_moves_total`, `_created_total`,
`_followups_total` (created with the `follow-up` label), `_completed_total` (each entry into Done, so a task finished
again counts again), `_reopens_total` (Done back to an open lane) and `_sendbacks_total` (Review back to work or Ready).
Each entry into Done also observes `starpulse_board_cycle_seconds` (first In Progress to Done, none for a task never In
Progress), `_merge_latency_seconds` (last Review entry to Done, none without one), `_working_seconds` and
`_lead_seconds` (first lane entry to Done). The durable consumer of the stream resumes where it stopped, so a move made
while the worker was down is counted, and a replacement adds its counts to the text the worker before it kept.

`open_tasks_exposition` counts the open board at the scrape: `starpulse_board_open_tasks{lane,held_by_person,
dependency_gated}`, the Waiting tasks by `depth` (open dependencies from a root) and the Waiting tasks whose dependency
can never be Done. The Page API relays both on `/metrics`."""

from collections.abc import Callable, Collection, Iterable, Mapping
from itertools import zip_longest
from typing import Any

from prometheus_client import CollectorRegistry, Counter, Histogram, generate_latest
from sqlalchemy.exc import OperationalError

from starpulse.event_log import lane_events, readers
from starpulse.event_log.event_log import Entry, EventLog
from starpulse.event_log.kept_text import carrying, kept_text
from starpulse.event_log.wake import StopEvent
from starpulse.flow_metrics.adapters.outbound.history import HistoryStore

__all__ = ["STATE", "BoardFlow", "metrics_of", "open_tasks_exposition", "waiting_depths"]

STATE = "board_flow.exposition"
FOLLOW_UP = "follow-up"

_LABELS = ["lane", "type", "kind", "size"]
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
        self._registry = CollectorRegistry()
        self._counters = {
            name: Counter(f"starpulse_board_{name}", help_, _LABELS, registry=self._registry)
            for name, help_ in (
                ("lane_moves", "Lane moves, by the lane entered"),
                ("created", "Tasks created, by the lane they were created in"),
                ("followups", "Tasks created with the follow-up label"),
                ("completed", "Entries into Done"),
                ("reopens", "Moves from Done back to an open lane, by the lane entered"),
                ("sendbacks", "Moves from Review back to work or Ready, by the lane entered"),
            )
        }
        self._spans = {
            name: Histogram(
                f"starpulse_board_{name}_seconds",
                f"Seconds of each task entering Done: {name.replace('_', ' ')}",
                _LABELS[1:],
                buckets=_SECONDS,
                registry=self._registry,
            )
            for name in _SPANS
        }
        self._reader = events.read(readers.BOARD_FLOW, [lane_events.STREAM])
        self._carry = carrying(str(events.state(STATE)[1] or ""))
        self._keep()

    def catch_up(self) -> None:
        """Count every move the log holds past what was read, then return."""
        self._reader.catch_up(self._handle)
        self._keep()

    def follow(self, stop: StopEvent) -> None:
        """Count each move as it is appended, until `stop` is set."""
        self._reader.run(self._handle, stop, transient=(OperationalError,), after_batch=self._keep)

    def _handle(self, entry: Entry) -> None:
        task, lane, at = entry.fields["task"], entry.fields["lane"], entry.fields["time"]
        facts = self._titled({task}).get(task, {})
        kind, size = facts.get("kind") or "(none)", str(facts.get("size") or "(none)")
        shape = (entry.fields.get("type") or "(none)", kind, size)

        def count(name: str, at_lane: str = lane) -> None:
            self._counters[name].labels(at_lane, *shape).inc()

        count("lane_moves")
        path = self._history.lane_path(task)
        move = next((step for step in reversed(path) if step["at"] <= at), None)
        if move is None:  # the history lags the log: the move is counted, what it closes is not
            return
        before = [step for step in path if step["at"] < move["at"]]
        roles = self._roles
        if move["from"] is None:
            count("created")
            if FOLLOW_UP in (facts.get("labels") or ()):
                count("followups")
        elif move["from"] == roles.done and lane not in (roles.done, roles.final):
            count("reopens")
        elif move["from"] == roles.review and lane in (roles.working, roles.ready):
            count("sendbacks")
        if lane == roles.done:
            count("completed")
            self._observe(shape, at, path[0]["at"], before)

    def _observe(self, shape: tuple[str, str, str], done: float, first: float, before: list[dict]) -> None:
        roles = self._roles
        started = [step["at"] for step in before if step["to"] == roles.working]
        reviewed = [step["at"] for step in before if step["to"] == roles.review]
        stays = [
            (step["at"], after["at"] if after else done)
            for step, after in zip_longest(before, before[1:])
            if step["to"] == roles.working
        ]
        spans = {
            "cycle": done - started[0] if started else None,
            "merge_latency": done - reviewed[-1] if reviewed else None,
            "working": sum(end - begin for begin, end in stays),
            "lead": done - first,
        }
        for name, seconds in spans.items():
            if seconds is not None:
                self._spans[name].labels(*shape).observe(seconds)

    def _keep(self) -> None:
        self._events.put_state(STATE, self._carry(generate_latest(self._registry).decode()))


def metrics_of(log: EventLog) -> Callable[[], str]:
    """The exposition the `signal-folds` worker last kept; empty before it kept one."""
    return kept_text(log, STATE)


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
    open_cards = [card for card in cards if card["state"] not in (roles.done, roles.final)]
    open_ids = {card["id"] for card in open_cards}
    held: dict[tuple[str, bool, bool], int] = {}
    for card in open_cards:
        key = (card["state"], bool(card.get("assignee")), bool(card["dependencies"]))
        held[key] = held.get(key, 0) + 1
    depths = list(waiting_depths(open_cards, roles.waiting).values())
    stale = sum(
        card["state"] == roles.waiting and any(dep not in open_ids and dead(dep) for dep in card["dependencies"])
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
        "# HELP starpulse_board_stale_waiting_tasks Waiting tasks with a dependency that is Archived or missing, so never Done.",
        "# TYPE starpulse_board_stale_waiting_tasks gauge",
        f"starpulse_board_stale_waiting_tasks {stale}",
        "",
    ]
    return "\n".join(lines)
