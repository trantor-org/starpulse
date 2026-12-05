"""Milestones.

- `GET /api/milestones`: a page of the open milestones, or of those named (`ids`) (`offset`, `limit`).
- `GET /api/milestones/{id}`: one milestone.
- `POST /api/milestones`: create one (201); a body in the old list shape is a 405.
- `PATCH /api/milestones/{id}`: write the fields named over the `base` read of each, or restore it.
- `DELETE /api/milestones/{id}`: archive one.
- `POST /api/milestones/batch`: many of those three writes in order, one result or refusal each.
"""

from typing import TYPE_CHECKING
from urllib.parse import parse_qs

from starlette.requests import Request
from starlette.responses import Response

from starpulse.contracts.api.dto.requests import MilestoneBatchRequest, MilestoneCreateRequest, MilestonePatchRequest
from starpulse.views.adapters.inbound.api.answering import answer, reading, seams
from starpulse.views.adapters.inbound.api.table import ApiRoute, ReadRoute, WriteRoute
from starpulse.views.adapters.inbound.api.writing import create_body, model_body, returned
from starpulse.views.application.commands.milestones import (
    batch_milestones,
    create_milestone,
    delete_milestone,
    milestone_record,
    milestones_list,
    patch_milestone,
)
from starpulse.views.model.encoding import encode

if TYPE_CHECKING:  # annotation only
    from starpulse.views.adapters.inbound.api.routing import Api


@reading
def listed(request: Request) -> Response:
    asked = parse_qs(request.url.query, keep_blank_values=True)  # a blank or valueless parameter is still refused
    return answer(request, encode("milestones", milestones_list(asked, seams(request).board)), 200)


@reading
def record(request: Request) -> Response:
    return answer(request, encode("milestone", milestone_record(seams(request).board, request.path_params["id"])), 200)


def _a_list(sent: object) -> bool:
    # a list body was `offset`, `limit` and `filter`, each optional, so none of a create's names
    return isinstance(sent, list) or (isinstance(sent, dict) and sent.keys() <= {"offset", "limit", "filter"})


def routes(api: Api) -> list[ApiRoute]:
    board = api.board

    def created(request: Request) -> object:
        moved = "milestones are listed by GET /api/milestones with ids, offset or limit"
        return create_milestone(create_body(request, MilestoneCreateRequest, _a_list, moved), board)

    def patched(request: Request) -> object:
        return patch_milestone(model_body(request, MilestonePatchRequest), request.path_params["id"], board)

    def archived(request: Request) -> object:
        return delete_milestone(request.path_params["id"], board)

    def batched(request: Request) -> object:
        return batch_milestones(model_body(request, MilestoneBatchRequest), board)

    return [
        ReadRoute("/milestones", listed, frozenset({"ids", "offset", "limit"})),
        ReadRoute("/milestones/{id:path}", record),
        WriteRoute("/milestones", ("POST",), returned("milestone_create", created, 201)),
        WriteRoute("/milestones/batch", ("POST",), returned("milestone_batch", batched)),
        WriteRoute("/milestones/{id:path}", ("PATCH",), returned("milestone_patch", patched)),
        WriteRoute("/milestones/{id:path}", ("DELETE",), returned("milestone_archive", archived)),
    ]
