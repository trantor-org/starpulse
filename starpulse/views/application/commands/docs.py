"""The board's docs: list, read, create, patch, archive and batch."""

import posixpath
from collections.abc import Mapping
from typing import Any

from starpulse.board.model.seam import Board
from starpulse.contracts.api.dto.errors import refusal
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
from starpulse.views.application.commands.guard import batched, checked
from starpulse.views.application.commands.identity import accepted, served
from starpulse.views.application.commands.replays import Replays
from starpulse.views.application.commands.revisions import lock

_REPLAYS = Replays()


def docs_list(asked: Mapping[str, list[str]], board: Board) -> Docs:
    """The page of the docs the query `asked` keeps, bodies left out, an archived doc included, and how many it keeps.
    Named `ids` keep that order and skip a doc the board has none of; a `type` keeps every doc of it, an open one first.
    A query naming neither, or both, is refused, since nothing needs every doc."""
    values = {name: given[-1] for name, given in asked.items()}
    kept = checked(DocListRequest, lambda: DocListRequest.model_validate(values))
    if bool(kept.ids) == bool(kept.type):
        raise refusal(400, {"error": "name the docs or their type: ?ids=doc-1,doc-2 or ?type=guide"})
    if kept.type:
        page, total = board.docs(kept.type, kept.offset, kept.limit)
    else:
        found = [record for doc in (kept.ids or "").split(",") if (record := board.read_doc(doc))]
        page, total = found[kept.offset : kept.offset + kept.limit], len(found)
    items = [served({key: value for key, value in record.items() if key != "body"}) for record in page]
    return Docs.model_validate({"items": items, "total": total})


def doc_record(board: Board, doc: str) -> DocRecord:
    """The record of one doc with its body, an archived doc's included; 404 for a doc the board has none of."""
    return DocRecord.model_validate(served(_filed_as(board, doc)))


def create_doc(request: DocCreateRequest, board: Board) -> Accepted:
    """File the doc `request` names through the board's `create_doc`. Only the title is required. A `request_key` an
    earlier send carried answers that send's answer and files nothing."""
    return _REPLAYS.run(request.request_key, lambda: (201, _filed(request, board)))[1]


def patch_doc(request: DocPatchRequest, doc: str, board: Board) -> Accepted:
    """Write the fields `request` names into a doc, if each still reads as its base.

    A stale base, or a write to an archived doc that does not restore it, is 409. `archived: false` returns an archived
    doc to `folder` first; a `folder` on an open doc moves it there. A field already holding its value writes nothing.
    """
    fields, base = request.fields.model_dump(exclude_none=True), request.base.model_dump()
    with lock:
        current = _filed_as(board, doc)
        ident = current["id"]
        held = {**current, "folder": posixpath.dirname(current["path"])}
        if stale := [name for name in fields if base[name] != held.get(name)]:
            changed = f"{ident} changed since you read its {', '.join(stale)}: read it again"
            raise refusal(409, {"error": changed, "stale": stale, "current": {name: held.get(name) for name in stale}})
        if current["archived"]:
            if "archived" not in fields:
                raise refusal(409, {"error": f"{ident} is archived: PATCH it with archived false to restore it"})
            _taken(board.restore_doc(ident, fields.get("folder", "")))
        elif "folder" in fields:
            _taken(board.move_doc(ident, fields["folder"]))
        edits = {name: fields[name] for name in ("title", "type", "body") if name in fields}
        todo = {name: value for name, value in edits.items() if value != current.get(name)}
        if todo and not (written := board.edit_doc(ident, todo)).ok:  # a refused patch leaves the doc where it was
            back = None
            if current["archived"]:
                back = board.archive_doc(ident)
            elif "folder" in fields:
                back = board.move_doc(ident, held["folder"])
            if back is not None and not back.ok:
                stays = f"{ident} stays at {_filed_as(board, ident)['path']}: {back.output}"
                raise refusal(409, {"error": f"{written.output}; {stays}", "skill": written.skill})
            _taken(written)
    return Accepted.model_validate(accepted(current))


def delete_doc(doc: str, board: Board) -> Accepted:
    """Archive the open doc `doc` through the board's `archive_doc`."""
    with lock:
        if (current := board.read_doc(doc)) is None or current["archived"]:
            raise refusal(404, {"error": f"{doc} is not an open doc"})
        _taken(board.archive_doc(current["id"]))
    return Accepted.model_validate(accepted(current))


def batch_docs(request: DocBatchRequest, board: Board) -> DocsBatched:
    """Apply each op as its single route would, in order; an op refused answers its refusal and the rest still apply."""

    def applied(op: CreateDocOp | PatchDocOp | ArchiveDocOp) -> Accepted:
        match op:
            case CreateDocOp():
                return create_doc(op.body, board)
            case PatchDocOp():
                return patch_doc(op.body, op.id, board)
            case ArchiveDocOp():
                return delete_doc(op.id, board)

    return DocsBatched(results=batched(request.ops, applied))


def _filed_as(board: Board, doc: str) -> Mapping[str, Any]:
    if (record := board.read_doc(doc)) is None:
        raise refusal(404, {"error": f"{doc} is not a doc"})
    return record


def _filed(request: DocCreateRequest, board: Board) -> Accepted:
    if not request.title.strip():
        raise refusal(400, {"error": 'an add needs {"title": "<text>"}'})
    written = board.create_doc(request.title, request.model_dump(exclude_unset=True, exclude={"title", "request_key"}))
    if not written.ok:  # the writer refuses a detail it cannot store, or a title it cannot file
        raise refusal(400, {"error": written.output, "skill": written.skill})
    return Accepted.model_validate(accepted(board.read_doc(written.output) or {"id": written.output, "uuid": ""}))


def _taken(written: Any) -> None:
    if not written.ok:
        raise refusal(409, {"error": written.output, "skill": written.skill})
