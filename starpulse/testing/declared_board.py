"""The board a config declares, answering a client's creates and edits with the server's own handlers and no HTTP."""

import dataclasses
import json
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, NamedTuple, cast

import yaml
from pydantic import BaseModel

from starpulse.contracts.api.dto.errors import Refusal
from starpulse.event_log.readmodel.read_model import ReadModel
from starpulse.runtime.assembly import assemble, declared
from starpulse.runtime.placed import Placed
from starpulse.testing.policies import fresh_config, written
from starpulse.views.application.commands.tasks import Onto, create_task, patch_task

__all__ = ["DeclaredBoard", "declared_board"]

_LOCAL = "127.0.0.1"
_STATUSES = ["Ready", "Planned", "Waiting", "In Progress", "Review", "Needs attention", "Done"]  # lane-rule: scratch


class _Folding:
    """The read model, folding what was written before each read: no follower runs here."""

    def __init__(self, placed: Placed) -> None:
        self._placed = placed

    def __getattr__(self, name: str) -> Any:
        read = getattr(self._placed.read_model, name)
        if not callable(read):
            return read

        def folded(*args: Any, **kwargs: Any) -> Any:
            self._placed.catch_up()
            return read(*args, **kwargs)

        return folded


def _answered(call: Callable[[], Any], ok: int) -> tuple[int, dict[str, Any]]:
    try:
        status, body = ok, call()
    except Refusal as refused:
        status, body = refused.status, refused.model
    return status, body.model_dump(by_alias=True, exclude_unset=True) if isinstance(body, BaseModel) else body


class DeclaredBoard(NamedTuple):
    """The board's seam: `create(body)` and `patch(path, body)` answer `(status, reply)`; `records()` reads each task
    created; `judge(task, changes, comment)` is the verdict the task actor asks before a move."""

    create: Callable[[Mapping[str, Any]], tuple[int, dict[str, Any]]]
    patch: Callable[[str, Mapping[str, Any]], tuple[int, dict[str, Any]]]
    records: Callable[[], list[dict[str, Any]]]
    judge: Callable[..., Any]


def declared_board(base: Path, host: Path, bindings: Sequence[Mapping[str, Any]]) -> DeclaredBoard:
    """The board `host/starpulse.toml` declares, over a scratch store in `base`, with the policy `bindings` as its rules."""
    root = base / "board"
    root.mkdir()
    (root / "config.yml").write_text(
        yaml.safe_dump({"project_name": "demo", "statuses": _STATUSES, "task_prefix": "task"})
    )
    written(base, host, [{"name": "board-rules", "on": True, "bindings": list(bindings)}])
    config = fresh_config(base, host)
    config = dataclasses.replace(config, board={**config.board, "path": str(root)})
    board, machines, *_ = declared(config, host)
    placed = Placed(machines, board.keys, directory=base, roles=board.roles)
    built, feed = assemble(config, host, None, cast(ReadModel, _Folding(placed)))
    built.start(feed, "test", placed.log)
    made: list[str] = []
    moved: list[str] = []

    def create(body: Mapping[str, Any]) -> tuple[int, dict[str, Any]]:
        status, reply = _answered(
            lambda: create_task(_LOCAL, json.dumps(body).encode(), built.create, feed, built), 201
        )
        if status == 201:
            made.append(reply["task"])
        return status, reply

    def patch(path: str, body: Mapping[str, Any]) -> tuple[int, dict[str, Any]]:
        onto = Onto(feed, built, lambda _: False, lambda _: False, lambda _: False, None, None, None)
        status, reply = _answered(
            lambda: patch_task(_LOCAL, json.dumps(body).encode(), path.rsplit("/", 1)[-1], onto), 200
        )
        if status == 200 and "to" in reply:
            moved.append(reply["to"])
        return status, reply

    def records() -> list[dict[str, Any]]:
        return [{**(built.read(task) or {}), "parked_to": moved} for task in made]

    def judge(task: str, changes: Mapping[str, Any], comment: str) -> Any:
        placed.catch_up()
        return built.judge(task, changes, comment)

    return DeclaredBoard(create, patch, records, judge)
