"""The writes of one task's or milestone's documents: create, edit, archive and unarchive, each a write of a doc of the
board, which this judges by the document's rules."""

from collections.abc import Callable
from typing import TYPE_CHECKING, Any
from uuid import UUID

from pydantic import AnyUrl, TypeAdapter, ValidationError

from starpulse.board.model import write_steps
from starpulse.board.model.writes import ONE_SPEC, Written
from starpulse.contracts.api.dto.errors import (
    AlreadyOpen,
    ArchivedNeedsRestore,
    BadRequest,
    DocumentSpecExists,
    DocumentTaskLinkRefused,
    NotOpen,
    SkillBadRequest,
    TitleMissing,
)
from starpulse.contracts.api.dto.v1.documents import (
    DocumentCreateRequestV1,
    DocumentPatchRequestV1,
    DocumentReferenceTargetV1,
)
from starpulse.views.application.commands.docs import write_doc
from starpulse.views.application.commands.guard import PATCH_LOCK, current_etag, taken
from starpulse.views.application.commands.replays import again_since
from starpulse.views.model.documents import STORED_TYPES, Parent, document_etag, held_document, target_of

if TYPE_CHECKING:  # annotation only
    from starpulse.board import NativeBoard

_URL: TypeAdapter[AnyUrl] = TypeAdapter(AnyUrl)


#: Told the parent and the URL of each reference written, so a task is linked to the pull request it names.
Linked = Callable[[Parent, str], None]


def create_document(
    request: DocumentCreateRequestV1, parent: Parent, board: NativeBoard, key: str | None, linked: Linked
) -> str:
    """File the document `request` names under `parent` and answer its doc's key. A send under a retry `key`, which a
    client may repeat after a restart, answers the doc its parent already filed under that key within the last hour."""
    if not request.title.strip():
        raise TitleMissing().refused()
    if parent.kind == "task" and request.type in ("SPEC", "POSTMORTEM"):
        raise DocumentTaskLinkRefused(type=request.type, taskId=parent.id).refused()
    details = request.model_dump(exclude_none=True, exclude={"title", "type", "target"})
    details |= {"type": STORED_TYPES[request.type], parent.kind: parent.key}
    if request.target is not None:
        details["target"] = _cited(board, request.target)
    if request.type == "SPEC" and board.one_spec:
        details["single_spec"] = True
    written = board.create_doc(request.title, details, since=None if key is None else again_since(), request_key=key)
    write_steps.step("land")
    if not _unless_second_spec(written, parent).ok:  # a detail the writer cannot store, or a title it cannot file
        raise SkillBadRequest(error=written.output, skill=written.skill).refused()
    if request.target is not None and request.target.url is not None:
        linked(parent, request.target.url)
    return written.output


def edit_document(request: DocumentPatchRequestV1, ref: str, parent: Parent, board: NativeBoard, linked: Linked) -> str:
    """Write the fields `request` names into the open document `ref` of `parent`, if its etag still is the one read."""
    with PATCH_LOCK:
        write_steps.step("lock")
        current = held_document(board, parent, ref)
        current_etag(current["uuid"], request.etag, document_etag(current))
        write_steps.step("load")
        if current["archived"]:
            raise ArchivedNeedsRestore(ident=current["uuid"]).refused()
        fields = request.fields.model_dump(exclude_none=True, exclude={"target"})
        reference = current["type"] == "reference"
        if (target := request.fields.target) is not None:
            if not reference:
                raise BadRequest(error="only a REFERENCE has a target").refused()
            fields["target"] = _cited(board, target, own=current["uuid"])
        if reference and "body" in fields:
            raise BadRequest(error="a REFERENCE has no body").refused()
        write_doc(board, {**current, "target": target_of(current)}, fields)
        write_steps.step("land")
    if target is not None and target.url is not None:
        linked(parent, target.url)
    return current["uuid"]


def archive_document(ref: str, parent: Parent, board: NativeBoard) -> str:
    """Archive the open document `ref` of `parent`."""
    with PATCH_LOCK:
        write_steps.step("lock")
        current = held_document(board, parent, ref)
        if current["archived"]:
            raise NotOpen(noun="document", ref=ref).refused()
        write_steps.step("load")
        taken(board.archive_doc(current["uuid"]))
        write_steps.step("land")
    return current["uuid"]


def unarchive_document(ref: str, parent: Parent, board: NativeBoard) -> str:
    """Return the archived document `ref` of `parent` to where it was archived from."""
    with PATCH_LOCK:
        write_steps.step("lock")
        current = held_document(board, parent, ref)
        if not current["archived"]:
            raise AlreadyOpen(ident=current["uuid"]).refused()
        write_steps.step("load")
        written = board.restore_doc(current["uuid"], single_spec=board.one_spec)
        write_steps.step("land")
        taken(_unless_second_spec(written, parent))
    return current["uuid"]


def _cited(board: NativeBoard, target: DocumentReferenceTargetV1, own: str = "") -> dict[str, Any]:
    """`target` as a doc holds it; raises a 400 for a blank path, a URL that is none, or a `documentId` that names no
    document but `own`."""
    if target.path is not None and not target.path.strip():
        raise BadRequest(error="a reference's path is not blank").refused()
    if target.url is not None:
        try:
            _URL.validate_python(target.url)
        except ValidationError:
            raise BadRequest(error=f"{target.url!r} is not a URL").refused() from None
    if (cited := target.documentId) is not None and not _other_document(board, cited, own):
        raise BadRequest(error=f"{cited} is not a document a reference can cite").refused()
    return target.model_dump(mode="json", exclude_none=True)


def _other_document(board: NativeBoard, cited: UUID, own: str) -> bool:
    record = board.read_doc(str(cited))
    return record is not None and record["uuid"] == str(cited) != own


def _unless_second_spec(written: Written, parent: Parent) -> Written:
    """`written`, unless a second SPEC refused it, which raises as itself."""
    if written.rule == ONE_SPEC:
        raise DocumentSpecExists(milestoneId=parent.id).refused()
    return written
