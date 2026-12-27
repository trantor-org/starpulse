"""The board a config declares, answering a client's creates and edits with the server's own handlers and no HTTP."""

import dataclasses
import json
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, NamedTuple, cast

import yaml
from pydantic import BaseModel

from starpulse.actor.adapters.inbound.task_actor import TaskActor, guards_of, moves_of
from starpulse.actor.model.derivation import FACTS
from starpulse.actor.model.lane_order import unread
from starpulse.board.adapters.holder_idle import started
from starpulse.board.adapters.lane_requests import LaneRequests
from starpulse.board.model.bindings import policy_of, waits_of
from starpulse.bridge.subjects.last_event import last_event_is
from starpulse.contracts.api.dto.errors import Refusal
from starpulse.contracts.api.dto.requests import CreateRequest, MilestoneCreateRequest, TaskPatchRequest
from starpulse.contracts.api.dto.results import Created
from starpulse.event_log import latest
from starpulse.event_log.readmodel.read_model import ReadModel
from starpulse.event_log.wake import StopEvent
from starpulse.machine_engine import load_machine
from starpulse.machine_engine.model.snapshot import describe
from starpulse.machine_engine.model.state_roles import StateRoles
from starpulse.runtime.assembly import assemble, declared
from starpulse.runtime.config_file import settings_path
from starpulse.runtime.delivery_wiring import archiving, github_pulls, task_links
from starpulse.runtime.placed import Placed
from starpulse.testing import HANG_GUARD_S
from starpulse.testing.bridge.bucket import FakeBucket
from starpulse.testing.project.policies import fresh_config, written
from starpulse.views.application.commands.guard import with_request
from starpulse.views.application.commands.milestones import create_milestone
from starpulse.views.application.commands.tasks import Into, Onto, apply_edit, create_one
from starpulse.views.application.commands.tasks_v1 import archive_task_v1

__all__ = ["DeclaredBoard", "declared_board", "unread_watches"]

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


@with_request(CreateRequest, "Creating a task", context=lambda into: {"keys": into.board.keys})
def _create(request: CreateRequest, into: Into) -> Created:
    return create_one(request, into)


@with_request(
    TaskPatchRequest, "Writing a task", context=lambda task, onto: {"keys": getattr(onto.board, "keys", None)}
)
def _patch(request: TaskPatchRequest, task: str, onto: Onto) -> BaseModel:
    return apply_edit(request, task, onto)


class DeclaredBoard(NamedTuple):
    """The board's seam: `create(body)` and `patch(path, body)` answer `(status, reply)`; `delete(path, query)` is an
    agent's request to archive the task, with its `reason`, and answers the same; `records()` reads each task created,
    with whether it is `archived`; `judge(task, changes, comment)` is the verdict the task actor asks before a move;
    `milestone(title)` opens a milestone and answers its key; `hold(task, session)` pins the session that holds a task,
    as a start does; `red_pull(task, role)` links a task, as `delivers` or `cites`, to an open pull request whose checks
    failed.

    `run_actor(stop, **ports)` starts the task actor on this board as the server wires it, its moves judged and written
    by the board's rules, and returns it once it has derived every open task; `ports` are its session keyword arguments."""

    create: Callable[[Mapping[str, Any]], tuple[int, dict[str, Any]]]
    patch: Callable[[str, Mapping[str, Any]], tuple[int, dict[str, Any]]]
    records: Callable[[], list[dict[str, Any]]]
    judge: Callable[..., Any]
    run_actor: Callable[..., TaskActor]
    milestone: Callable[[str], str]
    hold: Callable[[str, str], None]
    red_pull: Callable[[str, str], None]
    delete: Callable[[str, Mapping[str, str]], tuple[int, dict[str, Any]]]


def unread_watches(
    bindings: Sequence[Mapping[str, Any]],
    machine: Path,
    read_as_declared: set[tuple[str, str]],
    meanings: Mapping[str, str],
) -> list[tuple[str, str]]:
    """The `(lane, fact)` watch rows of `bindings` that the task actor never reads on the board `machine`: an unknown
    fact, or a row its own lane order already supplies, unless `read_as_declared` names it. `meanings` is the role key
    the board's policy names each engine meaning by."""
    watches = waits_of(policy_of(bindings))
    loaded = load_machine(machine)
    roles = StateRoles.of_machine(dataclasses.replace(loaded, waits=watches), meanings)
    return [
        (lane, fact)
        for lane, fact in unread(watches, roles, describe(loaded.machine))
        if fact not in FACTS or (lane, fact) not in read_as_declared
    ]


def declared_board(
    base: Path, host: Path, bindings: Sequence[Mapping[str, Any]], roles: Mapping[str, str] | None = None
) -> DeclaredBoard:
    """The board `host/.starpulse/starpulse.toml` declares, over a scratch store in `base`, with the policy `bindings` as its rules
    and `roles` as its `roles` section; without one it acts on no lane."""
    root = base / "board"
    root.mkdir()
    (root / "config.yml").write_text(
        yaml.safe_dump({"project_name": "demo", "statuses": _STATUSES, "task_prefix": "task"})
    )
    written(base, host, [{"name": "board-rules", "on": True, "bindings": list(bindings), "roles": dict(roles or {})}])
    config = fresh_config(base, host)
    config = dataclasses.replace(config, board={**config.board, "path": str(root)})
    folder = settings_path(host).parent
    board, machines, *_ = declared(config, folder)
    placed = Placed(machines, board.keys, directory=base, roles=board.roles)
    built, feed = assemble(config, folder, None, cast(ReadModel, _Folding(placed)))
    built.start(feed, "test", placed.log)
    made: list[str] = []
    moved: list[str] = []

    def create(body: Mapping[str, Any]) -> tuple[int, dict[str, Any]]:
        status, reply = _answered(
            lambda: _create(_LOCAL, json.dumps(body).encode(), Into(feed, built, None, None, None)), 201
        )
        if status == 201:
            made.append(reply["task"])
        return status, reply

    onto = Onto(feed, built, lambda _: False, lambda _: False, lambda _: False, None, None, None)

    def patch(path: str, body: Mapping[str, Any]) -> tuple[int, dict[str, Any]]:
        status, reply = _answered(lambda: _patch(_LOCAL, json.dumps(body).encode(), path.rsplit("/", 1)[-1], onto), 200)
        if status == 200 and "to" in reply:
            moved.append(reply["to"])
        return status, reply

    def delete(path: str, query: Mapping[str, str]) -> tuple[int, dict[str, Any]]:
        task = path.rsplit("/", 1)[-1]
        return _answered(lambda: {"code": archive_task_v1("agent", query.get("reason"), task, onto)}, 200)

    def records() -> list[dict[str, Any]]:
        return [{**(built.read(task) or {}), "parked_to": moved, "archived": feed.is_archived(task)} for task in made]

    def judge(task: str, changes: Mapping[str, Any], comment: str) -> Any:
        placed.catch_up()
        return built.judge(task, changes, comment)

    def run_actor(stop: StopEvent, **ports: Any) -> TaskActor:
        latest.use(FakeBucket)  # where the actor reads each task's session rows
        edit, judged = archiving(built, feed.roles)
        placed.feed = feed  # each write is folded and told to the actor, as the server's follower does
        placed.follow(stop)
        actor = TaskActor(
            feed,
            github_pulls(placed.log),
            edit,
            built.waits,
            moves_of(feed.machines["board"]),
            judged,
            latest=lambda subject, since: last_event_is(placed.log.engine, subject, since),
            started=lambda task: started(placed.log.engine, task),
            read=built.read,
            requests=LaneRequests(placed.log.engine),
            memories=feed.actor_memories,
            guards=guards_of(feed.machines["board"]),
            **ports,
        )
        actor.start(stop)
        assert actor.ready.wait(HANG_GUARD_S), "the task actor never derived the board"
        return actor

    def milestone(title: str) -> str:
        return str(create_milestone(MilestoneCreateRequest(title=title), built).key)

    def hold(task: str, session: str) -> None:
        pinned = built.edit(task, {"assignee": session}, "", actor="starpulse/task-actor")
        assert pinned.ok, pinned.output

    def red_pull(task: str, role: str) -> None:
        uuid = (built.read(task) or {})["uuid"]
        task_links(placed.log).put(uuid, role, "change:github:acme/app:5", "test")
        verdict: dict[str, Any] = {"state": "open", "draft": False, "head": "abc", "branch": "", "checks": "failed"}
        verdict |= {"settled": True, "conflict": "mergeable", "unresolved": 0, "merge_commit": "", "merged_at": None}
        record: dict[str, Any] = {"repo": "acme/app", "number": 5, "state": "OPEN", "isDraft": False, "body": ""}
        record |= {"mergeable": "MERGEABLE", "baseRefName": "main", "headRefOid": "abc", "headRefName": None}
        record |= {"checks": "fail"}
        record |= {"rollup": None, "requiredChecks": [], "threads": 0, "updatedAt": "2026-11-02T00:00:00Z"}
        record |= {"mergedAt": None, "mergeSha": None, "fetchedAt": 0.0, "detail": {}, "said": verdict}
        github_pulls(placed.log).save([record])

    return DeclaredBoard(create, patch, records, judge, run_actor, milestone, hold, red_pull, delete)
