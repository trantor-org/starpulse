"""The board's milestones: list, read, create, patch, archive and batch."""

from collections.abc import Mapping
from typing import Any

from starpulse.board.model import write_steps
from starpulse.board.model.seam import Board
from starpulse.contracts.api.dto.errors import refusal
from starpulse.contracts.api.dto.milestones import MilestoneRecord, Milestones
from starpulse.contracts.api.dto.requests import (
    ArchiveMilestoneOp,
    CreateMilestoneOp,
    MilestoneBatchRequest,
    MilestoneCreateRequest,
    MilestoneListRequest,
    MilestonePatchRequest,
    PatchMilestoneOp,
)
from starpulse.contracts.api.dto.results import Accepted, MilestonesBatched
from starpulse.views.application.commands.guard import PATCH_LOCK, batched, checked_query, current_base, taken
from starpulse.views.application.commands.identity import accepted, served


def milestones_list(asked: Mapping[str, list[str]], board: Board) -> Milestones:
    """The page of the open milestones the board keeps and how many are open. Named `ids` keep instead those
    milestones in that order, an archived one included, and skip one the board has none of."""
    kept = checked_query(MilestoneListRequest, asked)
    if kept.ids is None:
        found = board.milestones()
    else:
        found = [record for ident in kept.ids.split(",") if (record := board.read_milestone(ident))]
    items = [served(record) for record in found[kept.offset : kept.offset + kept.limit]]
    return Milestones.model_validate({"items": items, "total": len(found)})


def milestone_record(board: Board, milestone: str) -> MilestoneRecord:
    """The record of one milestone, an archived milestone's included; 404 for one the board has none of."""
    return MilestoneRecord.model_validate(served(_filed_as(board, milestone)))


def create_milestone(request: MilestoneCreateRequest, board: Board) -> Accepted:
    """Open the milestone `request` names through the board's `create_milestone`. Only the title is required."""
    if not request.title.strip():
        raise refusal(400, {"error": 'an add needs {"title": "<text>"}'})
    written = board.create_milestone(request.title, request.model_dump(exclude_unset=True, exclude={"title"}))
    write_steps.step("land")
    if not written.ok:  # the writer refuses a detail it cannot store, or a title it cannot file
        raise refusal(400, {"error": written.output, "skill": written.skill})
    return Accepted.model_validate(accepted(board.read_milestone(written.output) or {"id": written.output, "uuid": ""}))


def patch_milestone(request: MilestonePatchRequest, milestone: str, board: Board) -> Accepted:
    """Write the fields `request` names into a milestone, if each still reads as its base.

    A stale base, or a write to an archived milestone that does not restore it, is 409. `archived: false` returns an
    archived milestone to the open ones first, and an edit refused after it says the restore stands. A field already
    holding its value writes nothing.
    """
    fields, base = request.fields.model_dump(exclude_none=True), request.base.model_dump()
    with PATCH_LOCK:
        write_steps.step("lock")
        current = _filed_as(board, milestone)
        ident = current["id"]
        current_base(ident, base, current, fields)
        write_steps.step("load")
        restoring = "archived" in fields
        if restoring and not current["archived"]:
            raise refusal(409, {"error": f"{ident} is already open: it has nothing to restore"})
        if current["archived"] and not restoring:
            raise refusal(409, {"error": f"{ident} is archived: PATCH it with archived false to restore it"})
        if restoring:
            taken(board.restore_milestone(ident))
        edits = {name: value for name, value in fields.items() if name != "archived" and value != current.get(name)}
        if edits and not (written := board.edit_milestone(ident, edits)).ok:
            kept = f"{ident} is restored, but its edit is refused: " if restoring else ""
            raise refusal(409, {"error": kept + written.output, "skill": written.skill})
        write_steps.step("land")
    return Accepted.model_validate(accepted(current))


def delete_milestone(milestone: str, board: Board) -> Accepted:
    """Archive the open milestone `milestone` through the board's `archive_milestone`."""
    with PATCH_LOCK:
        write_steps.step("lock")
        if (current := board.read_milestone(milestone)) is None or current["archived"]:
            raise refusal(404, {"error": f"{milestone} is not an open milestone"})
        write_steps.step("load")
        taken(board.archive_milestone(current["id"]))
        write_steps.step("land")
    return Accepted.model_validate(accepted(current))


def batch_milestones(request: MilestoneBatchRequest, board: Board) -> MilestonesBatched:
    """Apply each op as its single route would, in order; an op refused answers its refusal and the rest still apply."""

    def applied(op: CreateMilestoneOp | PatchMilestoneOp | ArchiveMilestoneOp) -> Accepted:
        match op:
            case CreateMilestoneOp():
                return create_milestone(op.body, board)
            case PatchMilestoneOp():
                return patch_milestone(op.body, op.id, board)
            case ArchiveMilestoneOp():
                return delete_milestone(op.id, board)

    return MilestonesBatched(results=batched(request.ops, applied))


def _filed_as(board: Board, milestone: str) -> Mapping[str, Any]:
    if (record := board.read_milestone(milestone)) is None:
        raise refusal(404, {"error": f"{milestone} is not a milestone"})
    return record
