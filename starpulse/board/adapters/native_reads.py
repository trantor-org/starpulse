"""The native board's reads: a task's History record, its state, the statuses of the lanes and the standing verdicts on its moves.

`NativeBoard` binds them.
"""

import json
import threading
from collections.abc import Callable, Collection, Mapping
from dataclasses import replace
from typing import Any

from starpulse.board.adapters.native_doc_index import DocIndex
from starpulse.board.adapters.native_record import _front_of, _live_criteria, _record_from, _typed
from starpulse.board.adapters.task_view import TaskView
from starpulse.board.model.judge import Judge
from starpulse.contracts.documents.doc_links import doc_id
lazy from starpulse.contracts.tasks.operator_ask import pending

#: How many tasks' standing verdicts `_standing` keeps, the oldest placed dropped first.
_STANDING_KEPT = 512

#: The columns a row's every event moves, which no rendered file holds: a verdict stays while the rest of the row does.
_MOVING = ("version", "updated_on")


def _standing(guard: Judge, view: TaskView) -> Callable[[str, Collection[str]], dict[str, dict[str, Any] | None]]:
    """The board rules' verdict on moving the task `task` to each of `lanes` as its History stands now: a lane with no
    refusing rule maps to None, and a task with no History to no lane.

    A task is read once and each lane judged once while it stands (its History row) under the same rules, the lanes asked
    together in one judgement, the verdicts shared by every reader thread: judging the rules is the read's largest cost. A machine
    trail a rule read is no part of the row, so each later read reads it again and judges anew once it has moved."""

    versions: dict[str, tuple[tuple, dict, str, dict[str, dict[str, Any] | None], dict[tuple[str, str], list]]] = {}
    judging = threading.Lock()

    def standing(task: str, lanes: Collection[str]) -> dict[str, dict[str, Any] | None]:
        if (row := view.row(task)) is None:
            return {}
        with judging:
            held = versions.get(row["id"])
            fields = json.dumps({key: value for key, value in row.items() if key not in _MOVING}, default=str)
            rules = guard.rules()
            content = (rules, fields)
            if (
                held is None
                or held[0] != content
                or any(list(guard.trail_of(*key)) != steps for key, steps in held[4].items())
            ):
                record = _record_from(row, {})
                held = versions[row["id"]] = (content, _front_of(record) | _typed(record), "", {}, {})
                if len(versions) > _STANDING_KEPT:
                    del versions[next(iter(versions))]
            trails = held[4]

            def trail_of(machine: str, key: str) -> list:
                if (machine, key) not in trails:
                    trails[machine, key] = list(guard.trail_of(machine, key))
                return trails[machine, key]

            if unjudged := [lane for lane in lanes if lane not in held[3]]:
                judge = replace(guard, rules=lambda: rules, trail_of=trail_of)
                held[3].update(judge.standings(held[1], held[2], unjudged))
            return {lane: held[3][lane] for lane in lanes}

    return standing


def _statuses(states: Mapping[str, Mapping[str, Any]]) -> tuple[str, ...]:
    """The status each labelled, non-final state of the Board machine spells, a hidden one after the rest."""
    lanes = [spec for spec in states.values() if spec.get("label") and not spec.get("final")]
    return tuple(spec["label"] for spec in sorted(lanes, key=lambda spec: bool(spec.get("hidden"))))


def _state_from(view: TaskView) -> Callable[[str], str | None]:
    """A lookup of the state (its lane id) of a task's History, None for a task with none."""

    def state(task: str) -> str | None:
        return None if (row := view.row(task)) is None else row["state_key"]

    return state


def _archived_from(view: TaskView) -> Callable[[str], bool]:
    """A lookup of whether a task's History is archived, False for a task with none."""

    def archived(task: str) -> bool:
        return (row := view.row(task)) is not None and bool(row["archived"])

    return archived


def _shown(record: dict[str, Any]) -> dict[str, Any]:
    """`record` as a reader takes it: a stuck task's `ask` is the one its mark holds."""
    return record | {"ask": pending(record["ask"], record["stuck"])}


def _served(
    view: TaskView,
    docs: DocIndex,
    spelled: Mapping[str, str],
    done: str | None,
    *,
    archived: bool,
    waiting: str | None = None,
) -> Callable[[str], dict[str, Any] | None]:
    """A board reader of a task's History record, its `documentation` the docs it owns then its links that name none; the archived reader answers any task, the live one an unarchived task or
    an archived Done one, which the board keeps readable.
    A Done or archived task has nothing left to start, and a task outside Waiting no event wait."""

    def read(task: str, /) -> dict[str, Any] | None:
        if (row := view.row(task)) is None:
            return None
        lane = row["state_key"]
        if not archived and row["archived"]:
            return None
        record = _shown(_record_from(row, spelled))
        record["documentation"] = _documentation(docs.owned(row["uuid"]), record)
        return {**record, "start_criteria": [] if archived else _live_criteria(record, lane, done, waiting)}

    return read


def _documentation(owned: list[str], record: Mapping[str, Any]) -> list[str]:
    """The docs a task owns, then its links that name none."""
    return [*owned, *(link for link in record["documentation"] if not doc_id(link))]


def _served_many(
    view: TaskView, docs: DocIndex, spelled: Mapping[str, str]
) -> Callable[..., dict[str, dict[str, Any]]]:
    """The records of many tasks, archived ones included, in as many statements for many as for one: each
    `_served`'s without `start_criteria`, with the `planRevisions` and `stateTimes` its row keeps. Without
    `with_comments` no record lists or reads one."""

    def read(tasks: Collection[str], /, *, with_comments: bool = True) -> dict[str, dict[str, Any]]:
        rows = view.rows(tasks, with_comments=with_comments)
        owned = docs.owned_by([row["uuid"] for row in rows.values()])
        found = {}
        for task, row in rows.items():
            record = _shown(_record_from(row, spelled))
            record["documentation"] = _documentation(owned.get(row["uuid"], []), record)
            found[task] = record | {"planRevisions": row["plan_revisions"], "stateTimes": row["state_times"]}
        return found

    return read
