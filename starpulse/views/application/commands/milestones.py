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
from starpulse.contracts.api.dto.requests import (
    MilestoneCreateRequest,
)
from starpulse.contracts.api.dto.results import Accepted
from starpulse.contracts.api.dto.v1_records import MilestonePatchRequestV1
from starpulse.views.application.commands.guard import (
    PATCH_LOCK,
    current_etag,
    taken,
)
from starpulse.views.model.etags import milestone_etag
from starpulse.views.model.identity import accepted

if TYPE_CHECKING:
    from starpulse.board import NativeBoard


def create_milestone(request: MilestoneCreateRequest, board: NativeBoard) -> Accepted:
    """Open the milestone `request` names through the board's `create_milestone`. Only the title is required."""
    if not request.title.strip():
        raise TitleMissing().refused()
    written = board.create_milestone(request.title, request.model_dump(exclude_unset=True, exclude={"title"}))
    write_steps.step("land")
    if not written.ok:  # the writer refuses a detail it cannot store, or a title it cannot file
        raise SkillBadRequest(error=written.output, skill=written.skill).refused()
    return Accepted.model_validate(accepted({"id": written.output, "uuid": written.uuid}))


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


def delete_milestone(milestone: str, board: NativeBoard, reason: str | None = None) -> Accepted:
    """Archive the open milestone `milestone` through the board's `archive_milestone`."""
    with PATCH_LOCK:
        write_steps.step("lock")
        if (current := board.read_milestone(milestone)) is None or current["archived"]:
            raise NotOpen(noun="milestone", ref=milestone).refused()
        write_steps.step("load")
        taken(board.archive_milestone(current["id"], reason))
        write_steps.step("land")
    return Accepted.model_validate(accepted(current))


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
