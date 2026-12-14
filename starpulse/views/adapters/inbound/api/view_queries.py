"""`GET /api/views/{id}`: the one GraphQL document a view stores in `starpulse.toml`, which its page sends to `/graphql`;
and `GET /api/views/{key}/model`: a built-in View's View model, ready to draw."""

from functools import partial

from starlette.requests import Request

from starpulse.contracts.api.declared import BODIES, Op
from starpulse.contracts.api.dto.errors import refusal
from starpulse.contracts.api.dto.graphql import ViewShown
from starpulse.views.adapters.inbound.api.answering import answers, seams
from starpulse.views.adapters.inbound.api.board import task_prefix
from starpulse.views.adapters.inbound.api.table import ApiRoute, ReadRoute
from starpulse.views.adapters.inbound.api.tasks import stream_position
from starpulse.views.adapters.inbound.compression import Encoded
from starpulse.views.application.queries.view_model import view_model


@answers("view")
def view(request: Request) -> ViewShown:
    name = request.path_params["id"]
    query = seams(request).services.views.get(name)
    if query is None:
        raise refusal(404, {"error": f"no view named {name}"})
    return ViewShown(name=name, query=query)


@answers("view_model")
def model(request: Request) -> Encoded:
    api = seams(request)
    key = request.path_params["key"]
    body = view_model(
        key, api.feed, api.history.worked, api.clock(), task_prefix(api.feed), partial(stream_position, api)
    )
    return Encoded(body, None)


routes: list[ApiRoute] = [
    ReadRoute("/views/{id}", view, op=Op("The GraphQL document a view stores", BODIES["view"])),
    ReadRoute(
        "/views/{key}/model",
        model,
        op=Op("A view's model", BODIES["view_model"]),
    ),
]
