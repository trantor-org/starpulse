"""The board's docs: list, read, create, upsert and archive."""

from typing import Any

from starpulse.board.model.seam import Board
from starpulse.contracts.api.dto.requests import DocCreateRequest, DocListRequest, DocPutRequest
from starpulse.views.application.commands.guard import may_write, source_refusal, with_request
from starpulse.views.application.commands.identity import accepted, served
from starpulse.views.application.commands.replays import Replays
from starpulse.views.application.commands.revisions import lock, revised

_REPLAYS = Replays()


@with_request(DocListRequest, "Listing docs")
def docs_list(request: DocListRequest, board: Board) -> tuple[int, dict[str, Any]]:
    """The page of the docs `request.filter` keeps, bodies left out, an archived doc included, and how many it keeps:
    the HTTP status and JSON body. Named `ids` keep that order and skip a doc the board has none of; a `type` keeps every
    doc of it, an open one first. A filter naming neither, or both, is refused, since nothing needs every doc."""
    kept = request.filter
    if bool(kept.ids) == bool(kept.type):
        return 400, {
            "error": 'name the docs or their type: {"filter": {"ids": ["doc-1"]}} or {"filter": {"type": "guide"}}'
        }
    if kept.type:
        page, total = board.docs(kept.type, request.offset, request.limit)
    else:
        found = [record for record in (board.read_doc(doc) for doc in kept.ids or []) if record]
        page, total = found[request.offset : request.offset + request.limit], len(found)
    return 200, {
        "items": [served({key: value for key, value in record.items() if key != "body"}) for record in page],
        "total": total,
    }


def doc_record(board: Board, doc: str) -> tuple[int, dict[str, Any]]:
    """The record of one doc with its body and `revision`, an archived doc's included: the HTTP status and JSON body."""
    if (record := board.read_doc(doc)) is None:
        return 404, {"error": f"{doc} is not a doc"}
    return 200, served(revised(record))


@with_request(DocCreateRequest, "Adding a doc")
def create_doc(request: DocCreateRequest, board: Board) -> tuple[int, dict[str, Any]]:
    """File the doc `request` names through the board's `create_doc`: the HTTP status and JSON body, which holds the new
    doc's id. Only the title is required. A `request_key` an earlier send carried answers that send's answer and files
    nothing."""
    return _REPLAYS.run(request.request_key, lambda: _filed(request, board))


def _filed(request: DocCreateRequest, board: Board) -> tuple[int, dict[str, Any]]:
    title = request.title
    if not title.strip():
        return 400, {"error": 'an add needs {"title": "<text>"}'}
    written = board.create_doc(title, request.model_dump(exclude_unset=True, exclude={"title", "request_key"}))
    if not written.ok:  # the writer refuses a detail it cannot store, or a title it cannot file
        return 400, {"error": written.output, "skill": written.skill}
    return 201, accepted(board.read_doc(written.output) or {"id": written.output, "uuid": ""})


@with_request(DocPutRequest, "Writing a doc")
def put_doc(request: DocPutRequest, doc: str, board: Board) -> tuple[int, dict[str, Any]]:
    """Upsert the fields `request` names into a doc, if the doc still reads `base`: the HTTP status and JSON body.

    A stale `base`, or a write to an archived doc that does not restore it, is 409. `archived: false` returns an
    archived doc to `folder` first; a `folder` on an open doc moves it there. A write that changes nothing writes nothing.
    """
    with lock:
        if (current := board.read_doc(doc)) is None:
            return 404, {"error": f"{doc} is not a doc"}
        ident = current["id"]
        if request.base != revised(current)["revision"]:
            return 409, {"error": f"{ident} changed since its revision {request.base}: read it again"}
        restoring = request.archived is False and current["archived"]
        if current["archived"] and not restoring:
            return 409, {"error": f"{ident} is archived: PUT it with archived false to restore it"}
        if request.folder is not None and request.archived is False and not restoring:
            return 400, {"error": "a folder names where a restored doc goes: an open doc has none to restore"}
        if restoring and not (written := board.restore_doc(ident, request.folder or "")).ok:
            return 409, {"error": written.output, "skill": written.skill}
        if request.folder is not None and not restoring:
            if not (written := board.move_doc(ident, request.folder)).ok:
                return 409, {"error": written.output, "skill": written.skill}
        fields = request.model_dump(exclude_unset=True, exclude={"base", "archived", "folder"})
        if todo := {field: value for field, value in fields.items() if value != current.get(field)}:
            if not (written := board.edit_doc(ident, todo)).ok:
                return 409, {"error": written.output, "skill": written.skill}
    return 200, accepted(current)


def delete_doc(source: str, doc: str, board: Board) -> tuple[int, dict[str, Any]]:
    """Archive the open doc `doc` through the board's `archive_doc`: the HTTP status and JSON body."""
    if not may_write(source):
        return source_refusal("Archiving a doc", source)
    with lock:
        if (current := board.read_doc(doc)) is None or current["archived"]:
            return 404, {"error": f"{doc} is not an open doc"}
        written = board.archive_doc(current["id"])
    if not written.ok:
        return 409, {"error": written.output, "skill": written.skill}
    return 200, accepted(current)
