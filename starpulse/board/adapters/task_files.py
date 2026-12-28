"""Give each task file under a test board's root its History."""

import uuid
from collections.abc import Iterator, Mapping
from pathlib import Path

from sqlalchemy import Engine
from sqlalchemy.dialects.sqlite import insert

from starpulse.board.adapters import item_uuid
from starpulse.board.adapters.native_record import _record_of
from starpulse.board.adapters.native_scan import _FOLDERS
from starpulse.board.adapters.task_history import Record, TaskHistory
from starpulse.event_log.schema.tables import milestones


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


def _files(root: Path) -> Iterator[tuple[str, dict, bool]]:
    """Every open, completed and archived task file under `root`."""
    for folder, settled in _FOLDERS:
        for path in sorted((root / folder).glob("*.md")):
            record = _record_of(path.read_text())
            yield record["id"] or path.stem, record, settled is not None


def import_task_files(root: Path, engine: Engine) -> None:
    history = TaskHistory()
    history.attach(engine)
    files: dict[str, tuple[dict, bool]] = {}
    for task, record, archived in _files(root):
        files.setdefault(task, (record, archived))  # the open file comes first, so an older copy never replaces it
    for task in dependencies_first({task: record for task, (record, _) in files.items()}):
        record, archived = files[task]
        if record.get("milestone"):
            with engine.begin() as db:  # a row folds to the milestone it names only when the milestone exists
                db.execute(
                    insert(milestones).on_conflict_do_nothing(),
                    {
                        "id": str(uuid.uuid7()),
                        "key": record["milestone"],
                        "title": record["milestone"],
                        "specs": [],
                        "adrs": [],
                        "at": 0.0,
                    },
                )
        history.imported(task, record | {"uuid": record.get("uuid") or item_uuid.mint()}, archived)
