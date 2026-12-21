"""Creates made by the store's writer: each spec as the record the writer checks, judges and stores, and its answer read
back as the task's key or the create's refusal."""

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any, NamedTuple

from starpulse.board.model.board_feed import BoardFeed
from starpulse.contracts.api.dto.errors import (
    AlreadyDone,
    Archived,
    BlockCycle,
    NotBlockable,
    OpenTwin,
    RefusedPosition,
    SessionClaimed,
    SessionHolds,
    SkillConflict,
    UnknownDependency,
    UnknownMilestone,
)
from starpulse.contracts.api.dto.requests import CreateRequest
from starpulse.contracts.refusals import Refusal
from starpulse.sessions.identity import same_session
from starpulse.views.application.commands.guard import Who, not_held

if TYPE_CHECKING:
    from starpulse.board import NativeBoard
    from starpulse.board.adapters.native_filing import Filing

#: What a refusal names a task that has no key yet.
NEW_TASK = "the new task"


class Filed(NamedTuple):
    """One spec of a create as its write takes it: its writer, its filled `details`, the refusal of its claim that needs
    no store and the task an earlier send of its `request_key` filed."""

    spec: CreateRequest
    who: Who
    by: str
    depth: int
    details: dict[str, Any]
    barred: Refusal | None
    filed: str | None
    repeats: int | None


def _holding(feed: BoardFeed, session: str) -> list[str]:
    """Every name a task may be held by that is `session`."""
    held = [
        str(agent.get("assignee"))
        for agent in feed.open_tasks({"assignee"})
        if agent["state"] == feed.roles.working and same_session(agent.get("assignee"), session)
    ]
    return list(dict.fromkeys([session, *held]))


def _record(one: Filed, filing: Filing, feed: BoardFeed, holding: dict[str, list[str]]) -> dict[str, Any]:
    spec, who, details = one.spec, one.who, one.details
    draft = filing.draft(spec.title, {**details, "created_by": one.by or who.writer}, who.actor)
    status, session = draft.pop("status"), who.session
    if spec.claim and session not in holding:
        holding[session] = _holding(feed, session)
    recorded, logged = feed.lane_records()
    return draft | {
        "title": spec.title,
        "description": spec.description.replace("\r\n", "\n").strip(),  # as a create stores it
        "actor": who.actor,
        "by": one.by,
        "created_by": who.created_by,
        "depth": str(one.depth) if one.depth else "",
        "session": session,
        "filed": one.filed,
        "repeats": one.repeats,
        "after": list(getattr(spec, "dependsOnNew", [])),
        "claim": spec.claim,
        "holding": holding.get(session, []) if spec.claim else [],
        "barred": one.barred is not None,
        "milestone": str(details.get("milestone") or "").strip(),
        "dependencies": details.get("dependencies", []),
        "blocks": spec.blocks or [],
        "status": status,
        "lane": filing.lane(status),
        "who": [who.actor, who.session, who.harness] if recorded else None,
        "logged": logged,
    }


def _refusal(one: Filed, answer: dict[str, Any], feed: BoardFeed) -> Refusal:
    """The refusal the writer's `answer` names."""
    match answer.pop("refused"):
        case "open_twin":
            return OpenTwin(**answer).refused()
        case "session_claimed":
            return SessionClaimed(**answer).refused()
        case "refused_position":
            return RefusedPosition(**answer).refused()
        case "barred":
            assert one.barred is not None
            return one.barred
        case "session_holds":
            return SessionHolds(task=NEW_TASK, holds=answer["holds"]).refused()
        case "unknown_milestone":
            return UnknownMilestone(**answer).refused()
        case "unknown_dependency":
            return UnknownDependency(**answer).refused()
        case "already_done":
            return AlreadyDone(task=answer["task"], consequence="there is nothing left to block").refused()
        case "archived":
            return Archived(**answer).refused()
        case "not_on_board":
            return not_held(feed, answer["task"])
        case "not_blockable":
            return NotBlockable(**answer).refused()
        case "block_cycle":
            chain = [NEW_TASK, *answer["chain"], NEW_TASK]
            return BlockCycle(on=answer["on"], chain=chain).refused()
        case "rules":
            return SkillConflict(**answer).refused()
        case code:
            raise ValueError(f"the writer refused a create for a reason this release does not know: {code}")


class Answered(NamedTuple):
    """The task the writer filed, or answered an earlier create of (`again`), and why each task its `blocks` names that
    the rules refused to make wait was not."""

    task: str
    again: bool
    unblocked: dict[str, str]


def file_by_writer(
    specs: Sequence[Filed], board: NativeBoard, feed: BoardFeed, since: float
) -> list[Answered | Refusal] | None:
    """Have the writer file `specs`, and make each task their `blocks` name wait, in one transaction: per spec, its
    answer or its refusal. None when this process or no writer makes them, so its caller does."""
    if (filing := board.filing()) is None:
        return None
    holding: dict[str, list[str]] = {}
    tasks = [_record(one, filing, feed, holding) for one in specs]
    if (answers := filing.send(tasks, since)) is None:
        return None
    feed.lanes_committed()
    return [
        _refusal(one, answer, feed) if "refused" in answer else Answered(**answer)
        for one, answer in zip(specs, answers, strict=True)
    ]
