"""A move to Review judged by a policy's rules over a real native board and a migrated store holding the pull request."""

import dataclasses
import json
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
from starpulse.contracts.pulls.pull_urls import pull_url
from starpulse.contracts.values.pull_values import ChecksVerdict, Conflict, ProposalState, TaskLinkRole
from starpulse.event_log.database.migrate import migrate
from starpulse.event_log.database.opening import database_url
from starpulse.event_log.log.event_log import EventLog, store_engine
from starpulse.event_log.schema.tables import pull_requests
from starpulse.runtime.adapter_kit.placed import Placed
from starpulse.runtime.collaborators.forge_changes import FORGE_CHANGES
from starpulse.runtime.config.loading import load

__all__ = ["review_after_push"]

_TASK_UUID = "0196b2f0-0000-7000-8000-00000000000a"  # the task file's own: a row exposes no id that is not a UUID


def review_after_push(
    base: Path,
    config: Path,
    bindings: Sequence[Mapping[str, Any]],
    *,
    conflict: str = Conflict.MERGEABLE,
    only: str = "clear",
    positions: tuple[int, ...] = (),
    trail: Sequence[Mapping[str, str]] = (),
    title: str = "Title",
    description: str = "Why",
    criterion: str = "",
) -> Written:
    """The write that moves `task-1` from In Progress to Review as an agent, judged by the rules of `bindings` that read the pull request.

    The rules kept are those at `positions`, else those with a clause on the field `only`, with no actor exempt. The task, on the board `config` declares in `base`, delivers pull request 5 of `acme/app`, whose
    verdict record the store holds with a `conflict` verdict and green checks; the qa machine holds the `trail` of steps
    (`state` and `event`, oldest first) for the task. The `criterion` is checked on the task. The result is `Written`: `ok`, and the board's `output` when it refuses.
    """
    declared = policy_of(bindings)
    clear = [
        rule
        for rule in declared.rules
        if (rule.position in positions if positions else f'"field": "{only}"' in json.dumps(rule.condition))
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
            "references": [pull_url(FORGE_CHANGES, "acme/app", 5)],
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
                "updated_on": "2026-11-02T00:00:00Z",
                "verdict": {
                    "state": ProposalState.OPEN,
                    "draft": False,
                    "head": "abc",
                    "branch": "",
                    "checks": ChecksVerdict.PASSED,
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
        mock.patch.object(native.ReadModel, "task_steps", lambda _self, machine, task: list(trail)),
    ):
        board.start(Placed().draw(), "test", log)
        import_task_files(Path(board.source), log.engine)
        TaskLinks(log.engine).put(_TASK_UUID, TaskLinkRole.DELIVERS, "change:github:acme/app:5", "test")
        assert board.writer is not None
        return board.writer("task-1", "Review", "agent")
