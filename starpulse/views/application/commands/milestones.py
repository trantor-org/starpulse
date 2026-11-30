"""The board's milestones: list, read, create, upsert and archive."""

from typing import Any

from starpulse.board.model.seam import Board
from starpulse.contracts.api.dto.requests import MilestoneCreateRequest, MilestoneListRequest, MilestonePutRequest
from starpulse.views.application.commands.guard import may_write, source_refusal, with_request
from starpulse.views.application.commands.identity import named, served
from starpulse.views.application.commands.revisions import lock, revised


@with_request(MilestoneListRequest, "Listing milestones")
def milestones_list(request: MilestoneListRequest, board: Board) -> tuple[int, dict[str, Any]]:
    """The page of the open milestones the board keeps, each with its `revision`, and how many are open: the HTTP
    status and JSON body."""
    kept = board.milestones()
    return 200, {
        "items": [served(revised(record)) for record in kept[request.offset : request.offset + request.limit]],
        "total": len(kept),
    }


def milestone_record(board: Board, milestone: str) -> tuple[int, dict[str, Any]]:
    """The record of one milestone with its `revision`, an archived milestone's included: the HTTP status and JSON body."""
    if (record := board.read_milestone(milestone)) is None:
        return 404, {"error": f"{milestone} is not a milestone"}
    return 200, {"milestone": served(revised(record))}


@with_request(MilestoneCreateRequest, "Adding a milestone")
def create_milestone(request: MilestoneCreateRequest, board: Board) -> tuple[int, dict[str, Any]]:
    """Open the milestone `request` names through the board's `create_milestone`: the HTTP status and JSON body, which
    holds the new milestone's id. Only the title is required."""
    title = request.title
    if not title.strip():
        return 400, {"error": 'an add needs {"title": "<text>"}'}
    written = board.create_milestone(title, request.model_dump(exclude_unset=True, exclude={"title"}))
    if not written.ok:  # the writer refuses a detail it cannot store, or a title it cannot file
        return 400, {"error": written.output, "skill": written.skill}
    return 201, named(board.read_milestone(written.output) or {"id": written.output, "uuid": ""}, "milestone")


@with_request(MilestonePutRequest, "Writing a milestone")
def put_milestone(request: MilestonePutRequest, milestone: str, board: Board) -> tuple[int, dict[str, Any]]:
    """Upsert the fields `request` names into a milestone, if it still reads `base`: the HTTP status and JSON body.

    A stale `base`, or a write to an archived milestone that does not restore it, is 409. `archived: false` returns an
    archived milestone to the open ones first, and an edit refused after it says the restore stands. `changed` names what the write changed; one that changes nothing writes
    nothing.
    """
    with lock:
        if (current := board.read_milestone(milestone)) is None:
            return 404, {"error": f"{milestone} is not a milestone"}
        if request.base != revised(current)["revision"]:
            return 409, {"error": f"{milestone} changed since its revision {request.base}: read it again"}
        ident = current["id"]
        restoring = request.archived is False and current["archived"]
        if request.archived is False and not restoring:
            return 409, {"error": f"{ident} is already open: it has nothing to restore"}
        if current["archived"] and not restoring:
            return 409, {"error": f"{ident} is archived: PUT it with archived false to restore it"}
        if restoring and not (written := board.restore_milestone(ident)).ok:
            return 409, {"error": written.output, "skill": written.skill}
        changed = ["archived"] if restoring else []
        fields = request.model_dump(exclude_unset=True, exclude={"base", "archived"})
        if todo := {field: value for field, value in fields.items() if value != current.get(field)}:
            if not (written := board.edit_milestone(ident, todo)).ok:
                kept = f"{ident} is restored, but its edit is refused: " if restoring else ""
                return 409, {"error": kept + written.output, "skill": written.skill}
            changed += list(todo)
    return 200, named(current, "milestone", changed=changed)


def delete_milestone(source: str, milestone: str, board: Board) -> tuple[int, dict[str, Any]]:
    """Archive the open milestone `milestone` through the board's `archive_milestone`: the HTTP status and JSON body."""
    if not may_write(source):
        return source_refusal("Archiving a milestone", source)
    with lock:
        if (current := board.read_milestone(milestone)) is None or current["archived"]:
            return 404, {"error": f"{milestone} is not an open milestone"}
        written = board.archive_milestone(current["id"])
    if not written.ok:
        return 409, {"error": written.output, "skill": written.skill}
    return 200, named(current, "milestone")
