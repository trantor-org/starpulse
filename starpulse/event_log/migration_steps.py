"""The migration steps a field slice adds so an open task reads as the current model.

History is never rewritten: a step appends Events to a task's stream and changes no stored row. A step is a function of the
task's folded row that returns the Events to append, none when the row already holds what it adds. Each step that ran
leaves a `Migrated` Event naming it, so a run twice appends nothing the second time, and a task that cannot be migrated
stays legacy and is reported by id."""

import re
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

import yaml

from starpulse.contracts import routing
from starpulse.contracts.classification import from_labels
from starpulse.event_log.readmodel.fold import IDENTITY_KEYS, Row, replay
from starpulse.event_log.store import CannotUpcast, EventStore, NewEvent
from starpulse.event_log.store.event_store import MIGRATED, MIGRATION
from starpulse.machine_engine.model.board_lanes import lane_id

Step = Callable[[Row], Sequence[NewEvent]]

_SECTION = re.compile(r"^## Start Criteria\s*$(.*?)(?=^## |\Z)", re.M | re.S)
_FENCE = re.compile(r"```ya?ml\s*\n(.*?)```", re.S)

RETIRED = "retired: kept as file text, never as Events"
"""The legacy reason of a retired task."""

STEPS: dict[str, Step] = {}
"""Every step by name, in the order a field slice registered it."""


def step(name: str) -> Callable[[Step], Step]:
    """Register the decorated function as the migration step `name`."""

    def register(function: Step) -> Step:
        STEPS[name] = function
        return function

    return register


@dataclass
class Report:
    appended: int = 0
    """The Events appended, the `Migrated` markers included."""
    legacy: list[str] = field(default_factory=list)
    """The tasks still legacy after the run, or that a step could not migrate, by id."""
    before: Counter[str] = field(default_factory=Counter)
    """Per routing field, the open tasks whose `meta` named it before the run."""
    after: Counter[str] = field(default_factory=Counter)
    """Per routing field, the open tasks whose row held it after the run; a field short of its `before` count is a value its
    field refuses."""
    keys: dict[str, tuple[int, int]] = field(default_factory=dict)
    """Each identity and actor key by the tasks whose `meta` held it before the run and whose field holds it after."""


def migrate(store: EventStore, tasks: Sequence[str], steps: dict[str, Step] | None = None) -> Report:
    """Run each of `steps` (every registered one by default) over each of `tasks` that has not run it, one append per
    step and task, and report the tasks that still read legacy. A task with no History is skipped; a `StaleVersion`
    from a write racing the run propagates, and a rerun resumes, since a step that ran is recorded in the stream."""
    report = Report()
    keys = {key: [0, 0] for key in IDENTITY_KEYS}
    for task in tasks:
        report.before.update(_named(store, task))
        _count(keys, store, task, 0)
        stuck = False
        for name, run in (STEPS if steps is None else steps).items():
            try:
                report.appended += _run(store, task, name, run)
            except CannotUpcast:
                stuck = True
        report.after.update(_held(store, task))
        _count(keys, store, task, 1)
        if stuck or store.legacy("task", task):
            report.legacy.append(task)
    report.keys = {key: (before, after) for key, (before, after) in keys.items()}
    return report


def _count(keys: dict[str, list[int]], store: EventStore, task: str, side: int) -> None:
    # side 0 counts the keys `task` holds in its `meta` before the run, side 1 the keys it holds as fields after
    stored = store.read("task", task)
    if not stored or store.legacy("task", task):
        return
    row = replay(stored)
    for key, name in IDENTITY_KEYS.items():
        keys[key][side] += bool(row["meta"].get(key) if side == 0 else row[name])


def _run(store: EventStore, task: str, name: str, run: Step) -> int:
    stored = store.read("task", task)
    if not stored or any(event.type == MIGRATED and event.payload.get("step") == name for event in stored):
        return 0
    batch = [*run(replay(stored)), NewEvent(MIGRATED, {"step": name}, MIGRATION, MIGRATION)]
    store.append("task", task, stored[-1].version, batch)
    return len(batch)


def _named(store: EventStore, task: str) -> list[str]:
    """The routing fields a task's `meta` names, none for a legacy task, which no step gives a field."""
    row = _open(store, task)
    return [name for key, name in (*routing.ROUTED.items(), ("frozen", "frozen")) if row and row["meta"].get(key)]


def _held(store: EventStore, task: str) -> list[str]:
    """The routing fields a task's row holds, none for a legacy task."""
    row = _open(store, task)
    return [name for name in routing.FIELDS if row and row.get(name)]


def _open(store: EventStore, task: str) -> Row | None:
    stored = store.read("task", task)
    row = replay(stored) if stored else None
    return None if row is None or row["legacy"] else row


@step("kind-size-mode-fields")
def classified(row: Row) -> list[NewEvent]:
    """The edit that gives a Task each of kind, size and mode its labels name and it does not hold yet; a legacy Task
    stays legacy."""
    if row["legacy"]:
        raise CannotUpcast(row["legacy"])
    changes = {field: value for field, value in from_labels(row["labels"]).items() if row.get(field) is None}
    return [NewEvent("FieldsEdited", {"changes": changes}, MIGRATION, MIGRATION)] if changes else []


# A shape label an edit added after the first step ran, and before an edit set its field too, takes the field the same way.
step("shape-fields-from-edited-labels")(classified)


@step("routing-fields")
def routed(row: Row) -> list[NewEvent]:
    """The edit that gives a Task each routing field its `meta` holds and it does not hold yet; a legacy Task stays
    legacy. A value its field refuses stays in `meta` alone, and the report's counts show the gap."""
    if row["legacy"]:
        raise CannotUpcast(row["legacy"])
    changes = {
        name: value for name, value in routing.held(row["meta"]).items() if value is not None and row.get(name) is None
    }
    return [NewEvent("FieldsEdited", {"changes": changes}, MIGRATION, MIGRATION)] if changes else []


@step("identity-actor-fields")
def identified(row: Row) -> list[NewEvent]:
    """The edit that gives a Task each identity and actor field its `meta` key holds and it does not hold yet; a legacy Task
    stays legacy."""
    if row["legacy"]:
        raise CannotUpcast(row["legacy"])
    changes = {name: row["meta"][key] for key, name in IDENTITY_KEYS.items() if row["meta"].get(key) and not row[name]}
    return [NewEvent("FieldsEdited", {"changes": changes}, MIGRATION, MIGRATION)] if changes else []


@step("start-criteria-field")
def start_criteria(row: Row) -> list[NewEvent]:
    """The edit that gives a Task the Start Criteria field its description's legacy block names; a Task whose block holds
    an entry that is no event wait, like a legacy Task, stays unmigrated and is reported."""
    if row["legacy"]:
        raise CannotUpcast(row["legacy"])
    entries, unconverted = block_criteria(row["description"], strict=True)
    if unconverted:
        raise CannotUpcast(f"Start Criteria {', '.join(unconverted)} wait on no event")
    if row["start_criteria"] or not entries:
        return []
    return [NewEvent("FieldsEdited", {"changes": {"start_criteria": entries}}, MIGRATION, MIGRATION)]


@step("ask-field")
def asked(row: Row) -> list[NewEvent]:
    """The edit that gives a Needs attention Task the ask its description's `## Needs attention` paragraph holds; a Task
    whose paragraph is no ask (the task actor's reason, a legacy account) gets a fallback ask that keeps the paragraph as
    what happened. A legacy Task stays unmigrated and is reported."""
    from starpulse.contracts.operator_ask import fallback_ask, in_description, paragraph_in  # noqa: PLC0415 -- importing the board loads no pydantic

    if row["legacy"]:
        raise CannotUpcast(row["legacy"])
    if row["ask"] or lane_id(row["state"]) != "needs_attention":
        return []
    paragraph = " ".join(paragraph_in(row["description"]).split())
    ask = in_description(row["description"]) or fallback_ask(paragraph)
    return [NewEvent("FieldsEdited", {"changes": {"ask": ask}}, MIGRATION, MIGRATION)]


# A Needs attention task renewed before the ask was stored holds ask null though its `ask-field` marker is set; a new name runs once more.
step("ask-field-renewed")(asked)


def _declared(description: str, *, strict: bool = False) -> list[dict[str, Any]]:
    """The mappings of the description's legacy `start_criteria` block that carry an id, as written. No section, fence or
    key is no block; a `strict` read (the migration's) refuses a block it cannot read whole, which a step must not
    mark migrated as empty."""
    section = _SECTION.search(description)
    fenced = _FENCE.search(section.group(1)) if section else None
    try:
        parsed = yaml.safe_load(fenced.group(1)) if fenced else None
    except yaml.YAMLError as exc:
        if strict:
            raise CannotUpcast("its Start Criteria block is not valid YAML") from exc
        return []
    listed = parsed.get("start_criteria") if isinstance(parsed, dict) else None
    if strict and (fenced and parsed is not None and not isinstance(parsed, dict) or listed is not None and not isinstance(listed, list)):
        raise CannotUpcast("its Start Criteria block holds no start_criteria list")
    entries = listed if isinstance(listed, list) else []
    declared = [raw for raw in entries if isinstance(raw, dict) and raw.get("id")]
    if strict and len(declared) < len(entries):
        raise CannotUpcast("a Start Criteria entry is no mapping with an id")
    return declared


def _holds(entry: dict[str, Any]) -> bool:
    from pydantic import TypeAdapter, ValidationError  # noqa: PLC0415 -- importing the board loads no pydantic

    from starpulse.contracts.task_events import StartCriterion  # noqa: PLC0415

    try:
        TypeAdapter(StartCriterion).validate_python(entry)
    except ValidationError:
        return False
    return True


def block_criteria(description: str, *, strict: bool = False) -> tuple[list[dict[str, Any]], list[str]]:
    """The description's legacy block as Start Criteria entries, and the ids of those that are no event wait or the field would refuse."""
    entries: list[dict[str, Any]] = []
    unconverted: list[str] = []
    for raw in _declared(description, strict=strict):
        subject = raw.get("query") or raw.get("expr")
        if raw.get("kind") != "event" or not isinstance(subject, str) or not subject:
            unconverted.append(str(raw["id"]))
            continue
        entry: dict[str, Any] = {"id": str(raw["id"]), "kind": "event", "subject": subject}
        entry |= {
            key: str(raw[name]) for key, name in (("commit", "commit"), ("expectBy", "expect_by")) if raw.get(name)
        }
        entry |= {"acceptMet": True} if raw.get("accept_met") is True else {}
        if entry["id"] in {each["id"] for each in entries} or not _holds(entry):
            unconverted.append(entry["id"])
            continue
        entries.append(entry)
    return entries, unconverted
