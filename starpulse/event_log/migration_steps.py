"""The migration steps a field slice adds so an open task reads as the current model.

History is never rewritten: a step appends Events to a task's stream and changes no stored row. A step is a function of the
task's folded row that returns the Events to append, none when the row already holds what it adds. Each step that ran
leaves a `Migrated` Event naming it, so a run twice appends nothing the second time, and a task that cannot be migrated
stays legacy and is reported by id."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

from starpulse.contracts.classification import from_labels
from starpulse.event_log.readmodel.fold import Row, replay
from starpulse.event_log.store import CannotUpcast, EventStore, NewEvent
from starpulse.event_log.store.event_store import MIGRATED, MIGRATION

Step = Callable[[Row], Sequence[NewEvent]]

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
    """The tasks still legacy after the run, by id."""


def migrate(store: EventStore, tasks: Sequence[str], steps: dict[str, Step] | None = None) -> Report:
    """Run each of `steps` (every registered one by default) over each of `tasks` that has not run it, one append per
    step and task, and report the tasks that still read legacy. A task with no History is skipped; a `StaleVersion`
    from a write racing the run propagates, and a rerun resumes, since a step that ran is recorded in the stream."""
    report = Report()
    for task in tasks:
        for name, run in (STEPS if steps is None else steps).items():
            report.appended += _run(store, task, name, run)
        if store.legacy("task", task):
            report.legacy.append(task)
    return report


def _run(store: EventStore, task: str, name: str, run: Step) -> int:
    stored = store.read("task", task)
    if not stored or any(event.type == MIGRATED and event.payload.get("step") == name for event in stored):
        return 0
    try:
        batch = [*run(replay(stored)), NewEvent(MIGRATED, {"step": name}, MIGRATION, MIGRATION)]
    except CannotUpcast:
        return 0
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
