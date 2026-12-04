"""Docs.

- `GET /api/docs`: a page of the docs named (`ids`) or of a `type`, bodies left out (`offset`, `limit`).
- `GET /api/docs/{id}`: one doc with its body.
- `POST /api/docs`: create one (201); a body in the old list shape is a 405.
- `PATCH /api/docs/{id}`: write the fields named over the `base` read of each, or restore it.
- `DELETE /api/docs/{id}`: archive one.
- `POST /api/docs/batch`: many of those three writes in order, one result or refusal each.
"""

import json
from contextlib import suppress
from typing import TYPE_CHECKING
from urllib.parse import parse_qs

from starlette.requests import Request
from starlette.responses import Response

from starpulse.contracts.api.dto.errors import refusal
from starpulse.contracts.api.dto.requests import DocBatchRequest, DocCreateRequest, DocPatchRequest
from starpulse.views.adapters.inbound.api.answering import answer, reading, seams
from starpulse.views.adapters.inbound.api.table import ApiRoute, ReadRoute, WriteRoute
from starpulse.views.adapters.inbound.api.writing import model_body, returned, whole
from starpulse.views.application.commands.docs import (
    batch_docs,
    create_doc,
    delete_doc,
    doc_record,
    docs_list,
    patch_doc,
)
from starpulse.views.application.commands.guard import checked
from starpulse.views.model.encoding import encode

if TYPE_CHECKING:  # annotation only
    from starpulse.views.adapters.inbound.api.routing import Api


@reading
def listed(request: Request) -> Response:
    asked = parse_qs(request.url.query, keep_blank_values=True)  # a blank or valueless parameter is still refused
    return answer(request, encode("docs", docs_list(asked, seams(request).board)), 200)


@reading
def record(request: Request) -> Response:
    return answer(request, encode("doc", doc_record(seams(request).board, request.path_params["id"])), 200)


def _new_doc(request: Request) -> DocCreateRequest:
    """The create the body names; a caller still POSTing a list is told the method moved, not that its fields are bad."""
    raw, sent = whole(request), None
    with suppress(ValueError):
        sent = json.loads(raw)
    if isinstance(sent, dict) and "filter" in sent:
        refused = refusal(405, {"error": "docs are listed by GET /api/docs with ids or type"})
        refused.headers["Allow"] = "GET, HEAD, POST"
        raise refused
    return checked(DocCreateRequest, lambda: DocCreateRequest.model_validate_json(raw, strict=True))


def routes(api: Api) -> list[ApiRoute]:
    board = api.board

    def created(request: Request) -> object:
        return create_doc(_new_doc(request), board)

    def patched(request: Request) -> object:
        return patch_doc(model_body(request, DocPatchRequest), request.path_params["id"], board)

    def archived(request: Request) -> object:
        return delete_doc(request.path_params["id"], board)

    def batched(request: Request) -> object:
        return batch_docs(model_body(request, DocBatchRequest), board)

    return [
        ReadRoute("/docs", listed, frozenset({"ids", "type", "offset", "limit"})),
        ReadRoute("/docs/{id:path}", record),
        WriteRoute("/docs", ("POST",), returned("doc_create", created, 201)),
        WriteRoute("/docs/batch", ("POST",), returned("doc_batch", batched)),
        WriteRoute("/docs/{id:path}", ("PATCH",), returned("doc_patch", patched)),
        WriteRoute("/docs/{id:path}", ("DELETE",), returned("doc_archive", archived)),
    ]
