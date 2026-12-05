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

from starpulse.contracts.api.declared import BODIES, Op
from starpulse.contracts.api.dto.milestones import MilestoneRecord, Milestones
from starpulse.contracts.api.dto.requests import MilestoneBatchRequest, MilestoneCreateRequest, MilestonePatchRequest
from starpulse.views.adapters.inbound.api.answering import answers, seams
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

if TYPE_CHECKING:  # annotation only
    from starpulse.views.adapters.inbound.api.routing import Api


@answers("milestones")
def listed(request: Request) -> Milestones:
    asked = parse_qs(request.url.query, keep_blank_values=True)  # a blank or valueless parameter is still refused
    return milestones_list(asked, seams(request).board)


@answers("milestone")
def record(request: Request) -> MilestoneRecord:
    return milestone_record(seams(request).board, request.path_params["id"])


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
        ReadRoute(
            "/milestones",
            listed,
            frozenset({"ids", "offset", "limit"}),
            op=Op("A page of the open milestones, or of those named", BODIES["milestones"]),
        ),
        ReadRoute("/milestones/{id:path}", record, op=Op("One milestone, archived or open", BODIES["milestone"])),
        WriteRoute(
            "/milestones",
            ("POST",),
            returned("milestone_create", created, 201),
            op=Op("Create a milestone", BODIES["milestone_create"], MilestoneCreateRequest, status=("201",)),
        ),
        WriteRoute(
            "/milestones/batch",
            ("POST",),
            returned("milestone_batch", batched),
            op=Op("Apply many milestone writes in order", BODIES["milestone_batch"], MilestoneBatchRequest),
        ),
        WriteRoute(
            "/milestones/{id:path}",
            ("PATCH",),
            returned("milestone_patch", patched),
            op=Op(
                "Write or restore the fields of a milestone over their base",
                BODIES["milestone_patch"],
                MilestonePatchRequest,
            ),
        ),
        WriteRoute(
            "/milestones/{id:path}",
            ("DELETE",),
            returned("milestone_archive", archived),
            op=Op("Archive a milestone", BODIES["milestone_archive"]),
        ),
    ]
