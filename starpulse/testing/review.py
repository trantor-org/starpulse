"""A move to Review judged by a policy's rules over a real native board and a migrated store holding the pull request."""

import dataclasses
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any
from unittest import mock

import yaml

from starpulse.board.adapters import native, native_scan
from starpulse.board.adapters.task_files import import_task_files
from starpulse.board.adapters.task_links import TaskLinks
from starpulse.board.model.bindings import policy_of
from starpulse.board.model.writes import Written
from starpulse.event_log.event_log import EventLog, store_engine
from starpulse.event_log.migrate import migrate
from starpulse.event_log.opening import database_url
from starpulse.event_log.tables import pull_requests
from starpulse.runtime.config import load
from starpulse.runtime.placed import Placed

__all__ = ["review_after_push"]

_TASK_UUID = "0196b2f0-0000-7000-8000-00000000000a"  # the task file's own: a row exposes no id that is not a UUID


def review_after_push(
    base: Path,
    config: Path,
    bindings: Sequence[Mapping[str, Any]],
    *,
    conflict: str = "mergeable",
    only: str = "pulls_clear",
    positions: tuple[int, ...] = (),
    reason: str = "what a page or dashboard draws",
    trail: Sequence[Mapping[str, str]] = (),
    title: str = "Title",
    description: str = "Why",
    criterion: str = "",
) -> Written:
    """The write that moves `task-1` from In Progress to Review as an agent, judged by the rules of `bindings` that read the pull request.

    The rules kept are those at `positions`, else those requiring `only` (the `lens_verdict` ones also naming `reason`),
    with no actor exempt. The task, on the board `config` declares in `base`, delivers pull request 5 of `acme/app`, whose
    verdict record the store holds with a `conflict` verdict and green checks; the qa machine holds the `trail` of steps
    (`state` and `event`, oldest first) for the task. The `criterion` is checked on the task. The result is `Written`: `ok`, and the board's `output` when it refuses.
    """
    declared = policy_of(bindings)
    clear = [
        rule
        for rule in declared.rules
        if (
            rule.position in positions
            if positions
            else only in rule.require and (only != "lens_verdict" or reason in rule.reason)
        )
    ]
    assert clear
    held = dataclasses.replace(declared, rules=tuple(dataclasses.replace(rule, unless_actor=[]) for rule in clear))
    settings = {**load(config, adapters=False).board, "path": "board", "policy_rows": held}
    del settings["machine"]
    root = base / "board"
    (root / "tasks").mkdir(parents=True)
    (root / "config.yml").write_text(
        # lane-rule: the scratch board's statuses, the two lanes of the move under test
        yaml.safe_dump({"project_name": "demo", "statuses": ["In Progress", "Review"], "task_prefix": "task"})
    )
    checked = f"\n<!-- AC:BEGIN -->\n- [x] #1 {criterion}\n<!-- AC:END -->\n" if criterion else ""
    front = yaml.safe_dump(
        {
            "id": "task-1",
            "title": title,
            "status": "In Progress",  # lane-rule: the scratch board's lane of the move under test
            "uuid": _TASK_UUID,
            "references": ["https://github.com/acme/app/pull/5"],
        },
        sort_keys=False,
    )
    (root / "tasks" / "task-1 - Title.md").write_text(
        f"---\n{front}---\n\n"
        f"<!-- SECTION:DESCRIPTION:BEGIN -->\n{description}\n<!-- SECTION:DESCRIPTION:END -->\n{checked}"
    )
    engine = store_engine(database_url(None, base))
    migrate(engine)
    with engine.begin() as db:
        db.execute(
            pull_requests.insert(),
            {
                "repo": "acme/app",
                "number": 5,
                "state": "OPEN",
                "is_draft": False,
                "mergeable": "UNKNOWN",  # the column is still kept; no rule reads it
                "base": "main",
                "head": "abc",
                "body": "",
                "checks": "pass",
                "required": [],
                "threads": 0,
                "updated_at": "2026-11-02T00:00:00Z",
                "fetched_at": 0.0,
                "verdict": {
                    "state": "open",
                    "draft": False,
                    "head": "abc",
                    "branch": "",
                    "checks": "passed",
                    "settled": True,
                    "conflict": conflict,
                    "unresolved": 0,
                    "merge_commit": "",
                    "merged_at": None,
                },
            },
        )
    engine.dispose()
    log = EventLog(database_url(None, base))
    board = native.NativeBoard(settings, base)
    assert board is not None
    # one synchronous scan: a watch thread would race the move's History append
    with (
        mock.patch.object(native_scan.NativeScan, "start", lambda self, scanned=None: self.scan()),
        mock.patch.object(native.ReadModel, "machine_task", lambda _self, machine, task: {"trail": list(trail)}),
    ):
        board.start(Placed().draw(), "test", log)
        import_task_files(Path(board.source), log.engine)
        TaskLinks(log.engine).put(_TASK_UUID, "delivers", "change:github:acme/app:5", "test")
        assert board.writer is not None
        return board.writer("task-1", "Review", "agent")
