"""The migration steps a field slice adds so an open task reads as the current model.

History is never rewritten: a step appends Events to a task's stream and changes no stored row. A step is a function of the
task's folded row that returns the Events to append, none when the row already holds what it adds. Each step that ran
leaves a `Migrated` Event naming it, so a run twice appends nothing the second time, and a task that cannot be migrated
stays legacy and is reported by id."""

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

import yaml

from starpulse.contracts.classification import from_labels, shape_of
from starpulse.contracts.legacy_lanes import DONE, NEEDS_ATTENTION, spelled
from starpulse.event_log.readmodel.fold import Row, replay
from starpulse.event_log.store import CannotUpcast, EventStore, NewEvent, StoredEvent
from starpulse.event_log.store.event_store import MIGRATED, MIGRATION
from starpulse.yaml_load import load_yaml

Step = Callable[[Row], Sequence[NewEvent]]

_SECTION = re.compile(r"^## Start Criteria\s*$(.*?)(?=^## |\Z)", re.MULTILINE | re.DOTALL)
_FENCE = re.compile(r"```ya?ml\s*\n(.*?)```", re.DOTALL)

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


def migrate(store: EventStore, tasks: Sequence[str], steps: dict[str, Step] | None = None) -> Report:
    """Run each of `steps` (every registered one by default) over each of `tasks` that has not run it, one append per
    step and task, and report the tasks that still read legacy. A task with no History is skipped; a `StaleVersion`
    from a write racing the run propagates, and a rerun resumes, since a step that ran is recorded in the stream."""
    report = Report()
    for task in tasks:
        stuck = False
        for name, run in (STEPS if steps is None else steps).items():
            try:
                report.appended += _run(store, task, name, run)
            except CannotUpcast:
                stuck = True
        if stuck or store.legacy("task", task):
            report.legacy.append(task)
    return report


def pending(store: EventStore, tasks: Sequence[str], steps: dict[str, Step] | None = None) -> list[str]:
    """The `tasks` a `migrate` run would still change: those with a step that has no `Migrated` Event and would append
    Events, which a run killed part-way leaves. A Task created since the last run holds what each step adds, so it is
    none, as is one with no History or one that cannot be read as the current model."""
    found = []
    for task in tasks:
        try:
            stored = store.read("task", task)
        except CannotUpcast:
            continue
        todo = [run for name, run in (STEPS if steps is None else steps).items() if stored and not _ran(stored, name)]
        if todo and (row := replay(stored)) and any(_appends(run, row) for run in todo):
            found.append(task)
    return found


def _appends(run: Step, row: Row) -> bool:
    try:
        return bool(run(row))
    except CannotUpcast:
        return False


def _ran(stored: list[StoredEvent], name: str) -> bool:
    return any(event.type == MIGRATED and event.payload.get("step") == name for event in stored)


def _run(store: EventStore, task: str, name: str, run: Step) -> int:
    stored = store.read("task", task)
    if not stored or _ran(stored, name):
        return 0
    batch = [*run(replay(stored)), NewEvent(MIGRATED, {"step": name}, MIGRATION, MIGRATION)]
    store.append("task", task, stored[-1].version, batch)
    return len(batch)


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


@step("decide-kind-field")
def decided(row: Row) -> list[NewEvent]:
    """The kind alone of `classified`, for a `kind-decide` Task: ADR010 reads the field of a decide task archived before
    the first step ran."""
    if row["legacy"]:
        raise CannotUpcast(row["legacy"])
    if row.get("kind") is not None or from_labels(row["labels"]).get("kind") != "decide":
        return []
    return [NewEvent("FieldsEdited", {"changes": {"kind": "decide"}}, MIGRATION, MIGRATION)]


@step("strip-shape-labels")
def stripped(row: Row) -> list[NewEvent]:
    """The edit that takes the `kind-`, `size-` and `mode-` labels off an open Task, whose fields hold what they named
    (`kind-size-mode-fields` runs first); a legacy Task stays legacy."""
    if row["legacy"]:
        raise CannotUpcast(row["legacy"])
    if row["archived"] or spelled(row["state"]) == DONE:
        return []
    labels = [label for label in row["labels"] if shape_of(label) is None]
    return (
        [NewEvent("FieldsEdited", {"changes": {"labels": labels}}, MIGRATION, MIGRATION)]
        if labels != row["labels"]
        else []
    )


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


_ATTENTION = re.compile(r"(?ms)^## Needs attention[ \t]*\n+(?P<paragraph>.*?)(?:\n[ \t]*\n|^## |\Z)")


@step("ask-field")
def asked(row: Row) -> list[NewEvent]:
    """The edit that gives a Needs attention Task the ask its description's `## Needs attention` paragraph holds; a Task
    whose paragraph is no ask (the task actor's reason, a legacy account) gets a fallback ask that keeps the paragraph as
    what happened. A legacy Task stays unmigrated and is reported."""
    from starpulse.contracts.operator_ask import fallback_ask, parse  # noqa: PLC0415 -- importing the board loads no pydantic

    if row["legacy"]:
        raise CannotUpcast(row["legacy"])
    if row["ask"] or spelled(row["state"]) != NEEDS_ATTENTION:
        return []
    found = _ATTENTION.search(row["description"])
    paragraph = found["paragraph"].strip() if found else ""
    ask = parse(paragraph) or fallback_ask(" ".join(paragraph.split()))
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
        parsed = load_yaml(fenced.group(1)) if fenced else None
    except yaml.YAMLError as exc:
        if strict:
            raise CannotUpcast("its Start Criteria block is not valid YAML") from exc
        return []
    listed = parsed.get("start_criteria") if isinstance(parsed, dict) else None
    if strict and (
        fenced
        and parsed is not None
        and not isinstance(parsed, dict)
        or listed is not None
        and not isinstance(listed, list)
    ):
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
