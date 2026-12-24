"""The board's milestones: list, read, create, patch, archive and batch."""

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from starpulse.board.model import write_steps
from starpulse.contracts.api.dto.errors import (
    AlreadyOpen,
    ArchivedNeedsRestore,
    NotARecord,
    NotOpen,
    SkillBadRequest,
    SkillConflict,
    TitleMissing,
)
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
from starpulse.contracts.api.dto.v1_records import MilestonePatchRequestV1
from starpulse.views.application.commands.guard import (
    PATCH_LOCK,
    batched,
    checked_query,
    current_base,
    current_etag,
    taken,
)
from starpulse.views.model.etags import milestone_etag
from starpulse.views.model.identity import accepted, served

if TYPE_CHECKING:
    from starpulse.board import NativeBoard


def milestones_list(asked: Mapping[str, list[str]], board: NativeBoard) -> Milestones:
    """The page of the open milestones the board keeps and how many are open. Named `ids` keep instead those
    milestones in that order, an archived one included, and skip one the board has none of."""
    kept = checked_query(MilestoneListRequest, asked)
    if kept.ids is None:
        found = board.milestones()
    else:
        found = [record for record in board.read_milestones(kept.ids.split(",")) if record]
    items = [served(record) for record in found[kept.offset : kept.offset + kept.limit]]
    return Milestones.model_validate({"items": items, "total": len(found)})


def milestone_record(board: NativeBoard, milestone: str) -> MilestoneRecord:
    """The record of one milestone, an archived milestone's included; 404 for one the board has none of."""
    return MilestoneRecord.model_validate(served(_filed_as(board, milestone)))


def create_milestone(request: MilestoneCreateRequest, board: NativeBoard) -> Accepted:
    """Open the milestone `request` names through the board's `create_milestone`. Only the title is required."""
    if not request.title.strip():
        raise TitleMissing().refused()
    written = board.create_milestone(request.title, request.model_dump(exclude_unset=True, exclude={"title"}))
    write_steps.step("land")
    if not written.ok:  # the writer refuses a detail it cannot store, or a title it cannot file
        raise SkillBadRequest(error=written.output, skill=written.skill).refused()
    return Accepted.model_validate(accepted({"id": written.output, "uuid": written.uuid}))


def patch_milestone(request: MilestonePatchRequest, milestone: str, board: NativeBoard) -> Accepted:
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
            raise AlreadyOpen(ident=ident).refused()
        if current["archived"] and not restoring:
            raise ArchivedNeedsRestore(ident=ident).refused()
        if restoring:
            taken(board.restore_milestone(ident))
        _write(board, current, fields)
        write_steps.step("land")
    return Accepted.model_validate(accepted(current))


def edit_milestone_v1(request: MilestonePatchRequestV1, milestone: str, board: NativeBoard) -> Accepted:
    """Write the fields `request` names into the open milestone `milestone`, if its etag still is the one read."""
    with PATCH_LOCK:
        write_steps.step("lock")
        current = _filed_as(board, milestone)
        current_etag(current["id"], request.etag, milestone_etag(current))
        write_steps.step("load")
        if current["archived"]:
            raise ArchivedNeedsRestore(ident=current["id"]).refused()
        _write(board, current, request.fields.model_dump(exclude_none=True))
        write_steps.step("land")
    return Accepted.model_validate(accepted(current))


def restore_milestone(milestone: str, board: NativeBoard) -> Accepted:
    """Return the archived milestone `milestone` to the open ones, its specs with it."""
    with PATCH_LOCK:
        write_steps.step("lock")
        current = _filed_as(board, milestone)
        if not current["archived"]:
            raise AlreadyOpen(ident=current["id"]).refused()
        write_steps.step("load")
        taken(board.restore_milestone(current["id"]))
        write_steps.step("land")
    return Accepted.model_validate(accepted(current))


def delete_milestone(milestone: str, board: NativeBoard) -> Accepted:
    """Archive the open milestone `milestone` through the board's `archive_milestone`."""
    with PATCH_LOCK:
        write_steps.step("lock")
        if (current := board.read_milestone(milestone)) is None or current["archived"]:
            raise NotOpen(noun="milestone", ref=milestone).refused()
        write_steps.step("load")
        taken(board.archive_milestone(current["id"]))
        write_steps.step("land")
    return Accepted.model_validate(accepted(current))


def batch_milestones(request: MilestoneBatchRequest, board: NativeBoard) -> MilestonesBatched:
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


def _write(board: NativeBoard, current: Mapping[str, Any], fields: Mapping[str, Any]) -> None:
    """Write into the milestone the `fields` it does not hold already; a restore made just before stands if refused."""
    ident = current["id"]
    edits = {name: value for name, value in fields.items() if name != "archived" and value != current.get(name)}
    if edits and not (written := board.edit_milestone(ident, edits)).ok:
        kept = f"{ident} is restored, but its edit is refused: " if "archived" in fields else ""
        raise SkillConflict(error=kept + written.output, skill=written.skill, rule=written.rule).refused()


def _filed_as(board: NativeBoard, milestone: str) -> Mapping[str, Any]:
    if (record := board.read_milestone(milestone)) is None:
        raise NotARecord(noun="milestone", ref=milestone).refused()
    return record
