"""Give each task file under a test board's root its History, as `starpulse import-board` does for a served board."""

import uuid
from collections.abc import Iterator
from pathlib import Path

from sqlalchemy import Engine
from sqlalchemy.dialects.sqlite import insert

from starpulse.board.adapters.board_import import dependencies_first
from starpulse.board.adapters.native import _record_of, _Retired
from starpulse.board.adapters.native_scan import _FOLDERS
from starpulse.board.adapters.task_history import TaskHistory
from starpulse.event_log.tables import milestones


def _files(root: Path, engine: Engine) -> Iterator[tuple[str, dict, bool]]:
    """Every open, completed and archived task file under `root`, then every retired task of the store whose id no file holds."""
    held: set[str] = set()
    for folder, settled in _FOLDERS:
        for path in sorted((root / folder).glob("*.md")):
            record = _record_of(path.read_text())
            held.add(record["id"] or path.stem)
            yield record["id"] or path.stem, record, settled is not None
    retired = _Retired()
    retired.engine = engine
    for task, text in retired.pairs():
        if task not in held:
            yield task, _record_of(text), True


def import_task_files(root: Path, engine: Engine) -> None:
    history = TaskHistory()
    history.attach(engine)
    files: dict[str, tuple[dict, bool]] = {}
    for task, record, archived in _files(root, engine):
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
                        "event_id": "",
                    },
                )
        history.imported(task, record, archived)
