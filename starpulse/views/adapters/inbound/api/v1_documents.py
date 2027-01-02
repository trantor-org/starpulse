"""The documents of `/api/v1`, each listed, created, read and edited under its task or milestone, which its path names
by UUID or key; no write changes it, and a document is not found under another parent.

- `GET /api/v1/tasks/{taskId}/documents` and `/api/v1/milestones/{milestoneId}/documents`: a page of that parent's
  documents, narrowed by `filter`; `POST` files one (201).
- `GET` of `.../documents/{documentId}` reads one; `PATCH` writes the fields named over its `etag`.
- `POST .../documents/{documentId}:archive` and `:unarchive` answer the document in `view`, `FULL` when left out.
"""

from collections.abc import Callable
from functools import partial
from typing import TYPE_CHECKING, Any

from starlette.requests import Request

from starpulse.contracts.api.declared import BODIES, Op
from starpulse.contracts.api.dto.errors import NotHere
from starpulse.contracts.api.dto.v1.documents import (
    DocumentCreateRequestV1,
    DocumentPatchRequestV1,
    DocumentSummaryV1,
    DocumentsV1,
)
from starpulse.contracts.api.dto.v1.records import RecordRequestV1, RecordsRequestV1
from starpulse.views.adapters.inbound.api.answering import answers, query, seams
from starpulse.views.adapters.inbound.api.table import ApiRoute, ReadRoute, WriteRoute
from starpulse.views.adapters.inbound.api.writing import model_body, request_key, returned
from starpulse.views.application.commands.documents import (
    archive_document,
    create_document,
    edit_document,
    unarchive_document,
)
from starpulse.views.application.commands.guard import checked_query
from starpulse.views.application.commands.tasks import located
from starpulse.views.application.queries.documents_v1 import (
    MAX_DOCUMENTS,
    document_view,
    list_documents,
)
from starpulse.views.application.queries.list_filter import TAKES
from starpulse.views.application.queries.task.filter import pull_ref
from starpulse.views.model.documents import Parent, held_document

if TYPE_CHECKING:  # annotation only
    from starpulse.views.adapters.inbound.api.routing import Api


def _task(request: Request) -> Parent:
    feed = seams(request).feed
    key = located(feed, request.path_params["taskId"])[0]
    return Parent("task", key, str(feed.uuid_of(key)))


def _milestone(request: Request) -> Parent:
    ref = request.path_params["milestoneId"]
    if (record := seams(request).board.read_milestone(ref)) is None:
        raise NotHere(noun="milestone", ref=ref).refused()
    return Parent("milestone", record["id"], record["uuid"])


def _linked(request: Request, parent: Parent, url: str) -> None:
    cite, feed = seams(request).services.cite, seams(request).feed
    if cite and parent.kind == "task" and (ref := pull_ref(feed, url)):
        cite(parent.key, parent.id, [ref])


def _view(request: Request) -> str:
    return checked_query(RecordRequestV1, query(request)).view


def _answered(request: Request, parent: Parent, ref: str, view: str) -> DocumentSummaryV1:
    return document_view(held_document(seams(request).board, parent, ref), parent, view)


def _routes(one: str, of: Callable[[Request], Parent]) -> list[ApiRoute]:
    """The routes of the documents at `one`, whose parent `of` finds."""

    @answers("v1_documents")
    def listed(request: Request) -> DocumentsV1:
        asked = checked_query(RecordsRequestV1, query(request))
        return list_documents(asked, of(request), seams(request).board)

    @answers("v1_document")
    def read(request: Request) -> DocumentSummaryV1:
        view = _view(request)
        return _answered(request, of(request), request.path_params["documentId"], view)

    def created(request: Request) -> tuple[Request, Parent, str, str]:
        sent = model_body(request, DocumentCreateRequestV1)
        parent = of(request)
        ref = create_document(sent, parent, seams(request).board, request_key(request), partial(_linked, request))
        return request, parent, ref, "BASIC"

    def edited(request: Request) -> tuple[Request, Parent, str, str]:
        sent = model_body(request, DocumentPatchRequestV1)
        parent = of(request)
        board, linked = seams(request).board, partial(_linked, request)
        ref = edit_document(sent, request.path_params["documentId"], parent, board, linked)
        return request, parent, ref, "BASIC"

    def moved(write: Callable[..., str], request: Request) -> tuple[Request, Parent, str, str]:
        view, parent = _view(request), of(request)
        return request, parent, write(request.path_params["documentId"], parent, seams(request).board), view

    def answered(made: tuple[Request, Parent, str, str]) -> DocumentSummaryV1:
        return _answered(*made)

    item = f"{one}/{{documentId}}"
    listing = frozenset(RecordsRequestV1.model_fields)
    viewed: frozenset[str] = frozenset(RecordRequestV1.model_fields)
    record, written = BODIES["v1_document"], BODIES["v1_document_written"]
    actions: list[tuple[str, Callable[..., str]]] = [("archive", archive_document), ("unarchive", unarchive_document)]

    def action(verb: str, write: Callable[..., str]) -> ApiRoute:
        work: Callable[[Request], Any] = partial(moved, write)
        op = Op(verb.capitalize(), record, query=("view",))
        return WriteRoute(f"{item}:{verb}", ("POST",), returned("v1_document", work, read=answered), op=op)

    return [
        *(action(verb, write) for verb, write in actions),  # first: `{documentId}:archive` else reads as an id
        ReadRoute(
            one,
            listed,
            listing,
            op=Op(
                "List",
                BODIES["v1_documents"],
                query=tuple(RecordsRequestV1.model_fields),
                takes=TAKES["documents"],
                most=MAX_DOCUMENTS,
            ),
        ),
        WriteRoute(
            one,
            ("POST",),
            returned("v1_document_written", created, 201, read=answered),
            op=Op("Create", written, DocumentCreateRequestV1, status=("201",)),
        ),
        ReadRoute(item, read, viewed, op=Op("Get", record, query=("view",))),
        WriteRoute(
            item,
            ("PATCH",),
            returned("v1_document_written", edited, read=answered),
            op=Op("Update", written, DocumentPatchRequestV1),
        ),
    ]


def routes(api: Api) -> list[ApiRoute]:
    return [
        *_routes("/v1/tasks/{taskId}/documents", _task),
        *_routes("/v1/milestones/{milestoneId}/documents", _milestone),
    ]
