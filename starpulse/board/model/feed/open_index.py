"""The open board as the scheduler reads it, kept current by the read model's change stream instead of read whole per tick."""

from collections.abc import Callable, Collection
from threading import RLock
from typing import Any

from starpulse.board.model.feed.views import CARD_READS
from starpulse.event_log.readmodel.read_model import ReadModel
from starpulse.machine_engine.model.state_roles import StateRoles

#: Every card part the scheduler reads. Left out: what draws on the whole row or a live process (`readable`, `active`),
#: the long text, and the derived columns restated without moving a row's `seq`, which the change stream could not follow.
INDEX_READS = CARD_READS - {
    "readable", "active", "description", "final_summary", "criteria", "phase", "substate", "skill", "prs", "open_dependencies"
}
_BATCH = 1000


class OpenIndex:
    """Each open task's card by id, in id order. The first read builds it whole; each later read refreshes only the tasks the
    read model changed since the last, the tasks that depend on them (their `workable` follows a dependency) and the
    tasks `touch` names (a pull request link moves no row)."""

    def __init__(
        self,
        read_model: ReadModel,
        load: Callable[[Collection[str] | None], list[dict[str, Any]]],
        roles: StateRoles,
        horizon: Callable[[], float],
    ) -> None:
        self._read_model, self._load, self._roles, self._horizon = read_model, load, roles, horizon
        self._lock = RLock()
        self._cards: dict[str, dict[str, Any]] = {}
        self._ids: dict[str, str] = {}
        self._waiting: dict[str, set[str]] = {}
        self._dirty: set[str] = set()
        self._cursor: int | None = None
        self._ordered: list[dict[str, Any]] | None = None
        self._pruned = float("-inf")

    def touch(self, task_id: str) -> None:
        """Have the next read refresh the task, for a change that moves no task row."""
        with self._lock:
            self._dirty.add(task_id)

    def tasks(self) -> list[dict[str, Any]]:
        """The open tasks' cards, in id order, current as of this call."""
        with self._lock:
            self._catch_up()
            self._expire()
            if self._ordered is None:
                self._ordered = [self._cards[key] for key in sorted(self._cards)]
            return list(self._ordered)

    def _catch_up(self) -> None:
        if self._cursor is None:
            position = self._read_model.position()
            self._apply(set(), self._load(None))
            self._dirty.clear()
            self._cursor = position
            return
        changed, cursor = set(self._dirty), self._cursor
        while True:
            batch = self._read_model.since(cursor, _BATCH)
            for summary in batch:
                changed.add(summary["id"])
                if (known := self._ids.get(summary["uuid"])) is not None:
                    changed.add(known)
            cursor = batch[-1]["seq"] if batch else cursor
            if len(batch) < _BATCH:
                break
        if changed:
            refresh = changed.union(*(self._waiting.get(key, ()) for key in changed))
            self._apply(refresh, self._load(refresh))
        self._dirty -= changed
        self._cursor = cursor

    def _apply(self, refreshed: set[str], cards: list[dict[str, Any]]) -> None:
        for key in refreshed | {card["id"] for card in cards}:
            self._drop(key)
        for card in cards:
            self._cards[card["id"]] = card
            if card["uuid"]:
                self._ids[card["uuid"]] = card["id"]
            for dependency in card["dependencies"]:
                self._waiting.setdefault(dependency, set()).add(card["id"])
        self._ordered = None

    def _drop(self, key: str) -> None:
        if (card := self._cards.pop(key, None)) is None:
            return
        self._ids.pop(card["uuid"], None)
        for dependency in card["dependencies"]:
            if (waiting := self._waiting.get(dependency)) is not None:
                waiting.discard(key)
                if not waiting:
                    del self._waiting[dependency]

    def _expire(self) -> None:
        if (since := self._horizon()) <= self._pruned:
            return
        self._pruned = since
        done = self._roles.resting_end
        for card in [card for card in self._cards.values() if card["state"] == done and card["updated_at"] < since]:
            self._drop(card["id"])
            self._ordered = None
