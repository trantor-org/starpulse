"""The native board's reads: a task's History record, its state, the statuses of the lanes and the standing verdicts on its moves.

`NativeBoard` binds them.
"""

import json
import threading
from collections.abc import Callable, Collection, Mapping
from dataclasses import replace
from typing import Any

from sqlalchemy import Engine

from starpulse.board.adapters import stored_milestones
from starpulse.board.adapters.native.doc_index import DocIndex, _numbered
from starpulse.board.adapters.native.record import (
    _checklists,
    _front_of,
    _live_criteria,
    _owned_from,
    _record_from,
    _typed,
)
from starpulse.board.adapters.task.view import TaskView
from starpulse.board.model.judge import Judge
from starpulse.contracts.documents.doc_links import doc_id, upcast
from starpulse.event_log.database.pinned import connected
from starpulse.event_log.readmodel import rows
from starpulse.event_log.tasks.incident_scope import INCIDENT_LABEL
lazy from starpulse.contracts.tasks.operator_ask import pending
lazy from starpulse.event_log.sessions import tasks as session_tasks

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

    versions: dict[
        str, tuple[tuple, dict, str, dict[str, dict[str, Any] | None], dict[tuple[str, str], list], Any]
    ] = {}
    judging = threading.Lock()

    def standing(task: str, lanes: Collection[str]) -> dict[str, dict[str, Any] | None]:
        if (row := view.row(task)) is None:
            return {}
        with judging:
            held = versions.get(row["id"])
            if held is not None and held[5] is row:  # an unmoved row is the same object: nothing to encode
                fields = held[0][1]
            else:
                fields = json.dumps({key: value for key, value in row.items() if key not in _MOVING}, default=str)
            rules = guard.rules()
            content = (rules, fields)
            if (
                held is None
                or held[0] != content
                or any(list(guard.trail_of(*key)) != steps for key, steps in held[4].items())
            ):
                record = _record_from(row, {})
                held = versions[row["id"]] = (content, _front_of(record) | _typed(record), "", {}, {}, row)
                if len(versions) > _STANDING_KEPT:
                    del versions[next(iter(versions))]
            elif held[5] is not row:
                held = versions[row["id"]] = (*held[:5], row)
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


def _opened(
    engine: Callable[[], Engine | None],
) -> Callable[[str], tuple[dict[str, Any], dict[str, Any] | None] | None]:
    """A board reader of what one open of a task draws that its card lacks, assembled by one statement: the fields of
    its record a `FULL` view takes with its `sessions`, and its milestone's, None for none; None for a task with no History."""

    def read(task: str, /) -> tuple[dict[str, Any], dict[str, Any] | None] | None:
        if (bound := engine()) is None:
            return None
        with connected(bound) as db:
            if (found := rows.opened(db, task)) is None:
                return None
        milestone = found.pop("milestone")
        return _with_sessions(found), stored_milestones.opened(milestone) if milestone else None

    return read


def _full(engine: Callable[[], Engine | None]) -> Callable[[str], dict[str, Any] | None]:
    """A board reader of what a task's `FULL` view adds to its card, assembled by one statement: the fields of its
    record the view takes and its `sessions`; None for a task with no History."""

    def read(task: str, /) -> dict[str, Any] | None:
        if (bound := engine()) is None:
            return None
        with connected(bound) as db:
            if (found := rows.full(db, task)) is None:
                return None
        return _with_sessions(found)

    return read


def _with_sessions(found: dict[str, Any]) -> dict[str, Any]:
    """`_assembled` of a read that also holds the task's session bindings."""
    links = [link for row in found.pop("sessions") if (link := session_tasks.link_of(row))]
    return _assembled(found) | {"sessions": links}


def _assembled(found: dict[str, Any]) -> dict[str, Any]:
    """The record fields of what `rows.opened` or `rows.full` answers, as `_owned_from` spells them."""
    items = _checklists(found.pop("criteria"))
    incident, owned = found.pop("incident"), found.pop("owned")
    stored = {"documentation": upcast(found["documentation"])}
    return found | {
        "documentation": _documentation(_numbered(owned), stored),
        "acceptanceCriteria": items["ac"],
        "definitionOfDone": items["dod"],
        "actorMemory": {INCIDENT_LABEL: incident} if incident else {},
    }


def _served_many(view: TaskView, docs: DocIndex) -> Callable[..., dict[str, dict[str, Any]]]:
    """What many tasks own, archived ones included, in as many statements for many as for one: the fields of each's
    record but its comments, with the `planRevisions` and `stateTimes` its row keeps."""

    def read(tasks: Collection[str], /) -> dict[str, dict[str, Any]]:
        rows = view.owned(tasks)
        owned = docs.owned_by([row["uuid"] for row in rows.values()])
        found = {}
        for task, row in rows.items():
            record = _owned_from(row)
            record["documentation"] = _documentation(owned.get(row["uuid"], []), record)
            found[task] = record | {"planRevisions": row["plan_revisions"], "stateTimes": row["state_times"]}
        return found

    return read
