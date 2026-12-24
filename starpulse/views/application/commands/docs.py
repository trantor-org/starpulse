"""The board's docs: list, read, create, patch, archive and batch."""

import posixpath
from collections.abc import Collection, Mapping
from typing import TYPE_CHECKING, Any

from starpulse.board.model import write_steps
from starpulse.contracts.api.dto.errors import (
    AlreadyOpen,
    ArchivedNeedsRestore,
    NoDocSelector,
    NotARecord,
    NotOpen,
    SkillBadRequest,
    SkillConflict,
    TitleMissing,
)
from starpulse.contracts.api.dto.milestones import DocRecord, Docs
from starpulse.contracts.api.dto.requests import (
    ArchiveDocOp,
    CreateDocOp,
    DocBatchRequest,
    DocCreateRequest,
    DocListRequest,
    DocPatchRequest,
    PatchDocOp,
)
from starpulse.contracts.api.dto.results import Accepted, DocsBatched
from starpulse.contracts.api.dto.v1_records import DocCreateRequestV1, DocPatchRequestV1
from starpulse.views.application.commands.guard import (
    PATCH_LOCK,
    batched,
    checked,
    current_base,
    current_etag,
    taken,
)
from starpulse.views.application.commands.replays import Replays, again_since
from starpulse.views.model.etags import doc_etag
from starpulse.views.model.identity import accepted, served

if TYPE_CHECKING:
    from starpulse.board import NativeBoard

_REPLAYS = Replays()


def docs_list(asked: Mapping[str, list[str]], board: NativeBoard) -> Docs:
    """The page of the docs the query `asked` keeps, bodies left out, an archived doc included, and how many it keeps.
    Named `ids` keep that order and skip a doc the board has none of; a `type` keeps every doc of it, an open one first.
    A query naming neither, or both, is refused, since nothing needs every doc."""
    values = {name: given[-1] for name, given in asked.items()}
    kept = checked(DocListRequest, lambda: DocListRequest.model_validate(values))
    if bool(kept.ids) == bool(kept.type):
        raise NoDocSelector().refused()
    if kept.type:
        page, total = board.docs(kept.type, kept.offset, kept.limit)
    else:
        found = [record for record in board.read_docs((kept.ids or "").split(",")) if record]
        page, total = found[kept.offset : kept.offset + kept.limit], len(found)
    items = [served({key: value for key, value in record.items() if key != "body"}) for record in page]
    return Docs.model_validate({"items": items, "total": total})


def doc_record(board: NativeBoard, doc: str) -> DocRecord:
    """The record of one doc with its body, an archived doc's included; 404 for a doc the board has none of."""
    return DocRecord.model_validate(served(_filed_as(board, doc)))


def create_doc(request: DocCreateRequest, board: NativeBoard, besides: Collection[str] = ()) -> Accepted:
    """File the doc `request` names through the board's `create_doc`. Only the title is required. A `request_key` an
    earlier send carried answers that send's answer and files nothing; with no such key held, a doc of this title and
    owner filed within the last hour, and not one `besides` names, answers."""
    return _REPLAYS.run(request.request_key, lambda: _filed(request, board, besides))


def create_doc_v1(request: DocCreateRequestV1, board: NativeBoard) -> Accepted:
    """File the doc `request` names, as `create_doc` does, its `requestId` the key a send again is known by."""
    details = request.model_dump(exclude_unset=True, exclude={"requestId"})
    return create_doc(DocCreateRequest(**details, request_key=request.requestId), board)


def patch_doc(request: DocPatchRequest, doc: str, board: NativeBoard) -> Accepted:
    """Write the fields `request` names into a doc, if each still reads as its base.

    A stale base, or a write to an archived doc that does not restore it, is 409. `archived: false` returns an archived
    doc to `folder` first; a `folder` on an open doc moves it there. A field already holding its value writes nothing.
    """
    fields, base = request.fields.model_dump(exclude_none=True), request.base.model_dump()
    with PATCH_LOCK:
        write_steps.step("lock")
        current = _filed_as(board, doc)
        ident = current["id"]
        held = {**current, "folder": posixpath.dirname(current["path"])}
        current_base(ident, base, held, fields)
        write_steps.step("load")
        if current["archived"] and "archived" not in fields:
            raise ArchivedNeedsRestore(ident=ident).refused()
        _write(board, current, fields)
        write_steps.step("land")
    return Accepted.model_validate(accepted(current))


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


def batch_docs(request: DocBatchRequest, board: NativeBoard) -> DocsBatched:
    """Apply each op as its single route would, in order; an op refused answers its refusal and the rest still apply.
    Two creates of one batch are never matched to each other."""
    created: list[str] = []

    def applied(op: CreateDocOp | PatchDocOp | ArchiveDocOp) -> Accepted:
        match op:
            case CreateDocOp():
                made = create_doc(op.body, board, created)
                created.extend(filter(None, [made.key]))
                return made
            case PatchDocOp():
                return patch_doc(op.body, op.id, board)
            case ArchiveDocOp():
                return delete_doc(op.id, board)

    return DocsBatched(results=batched(request.ops, applied))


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
