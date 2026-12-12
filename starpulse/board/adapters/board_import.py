"""One verified import of a board (D11): each Task becomes `TaskImported` followed by its recorded lane history as
imported `Transitioned` Events, recorded runs become observed run Events, and replaying every Task is checked against
its record.

A lane history that ends elsewhere than the record, or that a Task lacks, is a gap the old writes left: the Task is
imported as the record shows it and listed in the report's `gaps`."""

from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, TypedDict

from pydantic import ConfigDict, JsonValue, TypeAdapter, ValidationError

from starpulse.board.adapters.task_history import KIND, WRITER, Record, seed
from starpulse.board.model.seam import OPERATOR
from starpulse.contracts.classification import Effort, Kind, Mode, Model, Size
from starpulse.contracts.operator_ask import OperatorAsk
from starpulse.contracts.task_events import StartCriteria
from starpulse.event_log.readmodel.fold import BrokenHistory, replay
from starpulse.event_log.store import EventStore, NewEvent

__all__ = ["Report", "import_board"]

#: A lane change as `HistoryStore.lane_entries` lists it: `(event_id, task, lane, at)`.
Lane = tuple[str, str, str, float]
#: A recorded run entry: its event id and its `runs:events` fields.
Run = tuple[str, dict[str, Any]]


class _Record(TypedDict, total=False):
    """A task file's record as the board reads one: an import refuses any other key or type."""

    __pydantic_config__ = ConfigDict(extra="forbid")  # type: ignore[misc]  # pydantic reads it off a TypedDict
    id: str
    uuid: str
    uuids: dict[str, JsonValue]
    title: str
    type: str
    status: str
    profile: str
    priority: str
    impact: str
    urgency: str
    tier: str
    labels: list[str]
    milestone: str
    source: str
    follows: str
    adrNeeded: str
    duplicateSearch: str
    duplicateResolution: str
    dependencies: list[str]
    dependencyNeeds: list[str]
    actorMemory: dict[str, JsonValue]
    frozen: dict[str, JsonValue]
    members: dict[str, JsonValue]
    references: list[str]
    documentation: list[str]
    modifiedFiles: list[str]
    description: str
    start_criteria: list[dict[str, JsonValue]]
    startCriteria: StartCriteria
    plan: str
    notes: str
    finalSummary: str
    needsAttention: str
    ask: OperatorAsk | None
    comments: list[dict[str, JsonValue]]
    assignee: str
    session: str
    createdBy: str
    aliases: list[str]
    acceptanceCriteria: list[dict[str, JsonValue]]
    definitionOfDone: list[dict[str, JsonValue]]
    kind: Kind | None
    size: Size | None
    mode: Mode | None
    model: Model | None
    effort: Effort | None


_RECORD = TypeAdapter(_Record)


def _refusal(record: Record) -> str | None:
    """Why `record` is no task record, naming the first field at fault, or None."""
    try:
        _RECORD.validate_python(record, strict=True)
    except ValidationError as invalid:
        error = invalid.errors()[0]
        return f"{'.'.join(map(str, error['loc']))}: {error['msg']}"
    return None


@dataclass
class Report:
    """What the import did and whether every Task replays to its record; `broken` lists a Task whose History cannot replay,
    `refused` a Task whose record holds a field no task has or one of the wrong type, with why, imported not at all."""

    tasks: int = 0
    imported: int = 0
    equal: int = 0
    differing: dict[str, list[str]] = field(default_factory=dict)
    gaps: list[str] = field(default_factory=list)
    broken: list[str] = field(default_factory=list)
    reconciled: list[str] = field(default_factory=list)
    runs: int = 0
    runs_imported: int = 0
    refused: dict[str, str] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return not (self.differing or self.broken or self.refused)


def _spelling(name: object) -> str:
    """A lane's id, the form `HistoryStore.lane_entries` lists: `In Progress` is `in_progress`."""
    return str(name or "").lower().replace(" ", "_").replace("-", "_")


def _new(kind: str, payload: dict[str, Any]) -> NewEvent:
    return NewEvent(kind, payload, OPERATOR, WRITER)


def _reconcile(store: EventStore, task: str, record: Record, report: Report) -> None:
    """Append one `FieldsEdited` carrying what the record moved on from its History (a write the old path never
    recorded), and list the Task."""
    wanted = seed(record, 0.0)
    drifted = {name: wanted[name] for name in _differing(store, task, record)}
    if drifted:
        edit = _new("FieldsEdited", {"changes": drifted, "imported": True})
        store.append(KIND, task, len(store.read(KIND, task)), [edit])
        report.reconciled.append(task)


def _import_task(store: EventStore, task: str, record: Record, lanes: list[Lane], report: Report) -> None:
    """Append the Task's History unless it has one; list it when its lane history does not end at the record."""
    ends = lanes[-1][2] if lanes else None
    if ends is None or _spelling(ends) != _spelling(record.get("status")):
        report.gaps.append(task)
    if store.head(KIND, task):
        _reconcile(store, task, record, report)
        return
    first = seed(record, 0.0)
    if lanes:
        first["state"] = ""
    version = len(store.append(KIND, task, 0, [_new("TaskImported", first)], at=lanes[0][3] if lanes else None))
    previous = ""
    for index, (_, _, lane, at) in enumerate(lanes):
        if index == len(lanes) - 1 and _spelling(lane) == _spelling(record.get("status")):
            lane = record["status"]
        version += len(
            store.append(
                KIND, task, version, [_new("Transitioned", {"from": previous, "to": lane, "imported": True})], at=at
            )
        )
        previous = lane
    if lanes and ends is not None and _spelling(ends) != _spelling(record.get("status")):
        move = {"from": previous, "to": record.get("status") or "", "imported": True}
        store.append(KIND, task, version, [_new("Transitioned", move)])
    report.imported += 1


def _differing(store: EventStore, task: str, record: Record) -> list[str]:
    """The Task fields whose replay differs from `record`."""
    row = replay(store.read(KIND, task))
    return [name for name, value in seed(record, 0.0).items() if row.get(name) != value]


def dependencies_first(records: Mapping[str, Record]) -> list[str]:
    """The tasks of `records`, each after the tasks it waits on that `records` holds: a dependency is a row naming a task, so the
    task it names is written first. A cycle is broken where it is met."""
    found = {name.casefold(): name for name in records}
    ordered: dict[str, None] = {}
    met: set[str] = set()

    def visit(task: str) -> None:
        if task in met:
            return
        met.add(task)
        for name in records[task].get("dependencies") or ():
            if (waited := found.get(str(name).casefold())) is not None:
                visit(waited)
        ordered[task] = None

    for task in records:
        visit(task)
    return list(ordered)


def import_board(
    store: EventStore,
    records: Mapping[str, Record],
    lanes: Iterable[Lane],
    runs: Iterable[Run],
    record_run: Callable[[str, dict[str, Any]], bool],
) -> Report:
    """Import `records` with their `lanes` and the recorded `runs` into `store`, once each, and verify every Task.

    `record_run(event_id, fields)` appends one run entry and says whether it was new; the caller owns the runs context."""
    by_task: dict[str, list[Lane]] = defaultdict(list)
    for lane in lanes:
        by_task[lane[1]].append(lane)
    report = Report(tasks=len(records))
    for task, record in records.items():
        if refusal := _refusal(record):
            report.refused[task] = refusal
    for task in dependencies_first({task: record for task, record in records.items() if task not in report.refused}):
        record = records[task]
        try:
            _import_task(store, task, record, by_task.get(task, []), report)
            differing = _differing(store, task, record)
        except BrokenHistory:
            report.broken.append(task)
            continue
        if differing:
            report.differing[task] = differing
        else:
            report.equal += 1
    for event_id, fields in runs:
        report.runs += 1
        report.runs_imported += record_run(event_id, fields)
    return report
