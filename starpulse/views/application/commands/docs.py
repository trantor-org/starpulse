"""The board's docs: list, read, create, patch, archive and batch."""

import posixpath
from collections.abc import Collection, Mapping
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
    DocCreateRequest,
)
from starpulse.contracts.api.dto.results import Accepted
from starpulse.contracts.api.dto.v1_records import DocCreateRequestV1, DocPatchRequestV1
from starpulse.views.application.commands.guard import (
    PATCH_LOCK,
    current_etag,
    taken,
)
from starpulse.views.application.commands.replays import Replays, again_since
from starpulse.views.model.etags import doc_etag
from starpulse.views.model.identity import accepted

if TYPE_CHECKING:
    from starpulse.board import NativeBoard

_REPLAYS = Replays()


def create_doc(request: DocCreateRequest, board: NativeBoard, besides: Collection[str] = ()) -> Accepted:
    """File the doc `request` names through the board's `create_doc`. Only the title is required. A `request_key` an
    earlier send carried answers that send's answer and files nothing; with no such key held, a doc of this title and
    owner filed within the last hour, and not one `besides` names, answers."""
    return _REPLAYS.run(request.request_key, lambda: _filed(request, board, besides))


def create_doc_v1(request: DocCreateRequestV1, board: NativeBoard) -> Accepted:
    """File the doc `request` names, as `create_doc` does, its `requestId` the key a send again is known by."""
    details = request.model_dump(exclude_unset=True, exclude={"requestId"})
    return create_doc(DocCreateRequest(**details, request_key=request.requestId), board)


def edit_doc_v1(request: DocPatchRequestV1, doc: str, board: NativeBoard) -> Accepted:
    """Write the fields `request` names into the open doc `doc`, if its etag still is the one read."""
    with PATCH_LOCK:
        write_steps.step("lock")
        current = _filed_as(board, doc)
        current_etag(current["id"], request.etag, doc_etag(current))
        write_steps.step("load")
        if current["archived"]:
            raise ArchivedNeedsRestore(ident=current["id"]).refused()
        _write(board, current, request.fields.model_dump(exclude_none=True))
        write_steps.step("land")
    return Accepted.model_validate(accepted(current))


def restore_doc(doc: str, board: NativeBoard) -> Accepted:
    """Return the archived doc `doc` to the folder of the board's docs it was archived from."""
    with PATCH_LOCK:
        write_steps.step("lock")
        current = _filed_as(board, doc)
        if not current["archived"]:
            raise AlreadyOpen(ident=current["id"]).refused()
        write_steps.step("load")
        taken(board.restore_doc(current["id"]))
        write_steps.step("land")
    return Accepted.model_validate(accepted(current))


def delete_doc(doc: str, board: NativeBoard) -> Accepted:
    """Archive the open doc `doc` through the board's `archive_doc`."""
    with PATCH_LOCK:
        write_steps.step("lock")
        if (current := board.read_doc(doc)) is None or current["archived"]:
            raise NotOpen(noun="doc", ref=doc).refused()
        write_steps.step("load")
        taken(board.archive_doc(current["id"]))
        write_steps.step("land")
    return Accepted.model_validate(accepted(current))


def _filed_as(board: NativeBoard, doc: str) -> Mapping[str, Any]:
    if (record := board.read_doc(doc)) is None:
        raise NotARecord(noun="doc", ref=doc).refused()
    return record


def _write(board: NativeBoard, current: Mapping[str, Any], fields: Mapping[str, Any]) -> None:
    """Restore or move the doc as `fields` asks, then edit it; a refused edit leaves it where it was."""
    ident = current["id"]
    if current["archived"]:
        taken(board.restore_doc(ident, fields.get("folder", "")))
    elif "folder" in fields:
        taken(board.move_doc(ident, fields["folder"]))
    edits = {name: fields[name] for name in ("title", "type", "body") if name in fields}
    todo = {name: value for name, value in edits.items() if value != current.get(name)}
    if todo and not (written := board.edit_doc(ident, todo)).ok:
        if current["archived"] or "folder" in fields:
            back = board.move_doc(ident, posixpath.dirname(current["path"]))
            if back.ok and current["archived"]:
                back = board.archive_doc(ident)
            if not back.ok:
                stays = f"{ident} stays at {_filed_as(board, ident)['path']}: {back.output}"
                raise SkillConflict(
                    error=f"{written.output}; {stays}", skill=written.skill, rule=written.rule
                ).refused()
        taken(written)


def _filed(request: DocCreateRequest, board: NativeBoard, besides: Collection[str]) -> Accepted:
    if not request.title.strip():
        raise TitleMissing().refused()
    details = request.model_dump(exclude_unset=True, exclude={"title", "request_key"})
    written = board.create_doc(request.title, details, since=again_since(), besides=besides)
    write_steps.step("land")
    if not written.ok:  # the writer refuses a detail it cannot store, or a title it cannot file
        raise SkillBadRequest(error=written.output, skill=written.skill).refused()
    return Accepted.model_validate(accepted(board.read_doc(written.output) or {"id": written.output, "uuid": ""}))
