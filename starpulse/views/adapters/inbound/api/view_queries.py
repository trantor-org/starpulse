"""`GET /api/views/{id}`: the one GraphQL document a view stores in `starpulse.toml`, which its page sends to `/graphql`;
`GET /api/views/{key}/model`: a built-in View's View model, ready to draw; and the Star Map's later reads, a machine
level's rows and one task's whole trail."""

from functools import partial

from starlette.requests import Request

from starpulse.contracts.api.declared import BODIES, Op
from starpulse.contracts.api.dto.errors import (
    NoView,
)
from starpulse.contracts.api.dto.graphql import ViewShown
from starpulse.views.adapters.inbound.api.answering import answers, seams
from starpulse.views.adapters.inbound.api.board import task_prefix
from starpulse.views.adapters.inbound.api.table import ApiRoute, ReadRoute
from starpulse.views.adapters.inbound.api.tasks import stream_position
from starpulse.views.adapters.inbound.compression import Encoded
from starpulse.views.application.queries.view_model import machine_rows, task_rows, view_model


@answers("view")
def view(request: Request) -> ViewShown:
    name = request.path_params["id"]
    query = seams(request).services.views.get(name)
    if query is None:
        raise NoView(name=name).refused()
    return ViewShown(name=name, query=query)


@answers("view_model")
def model(request: Request) -> Encoded:
    api = seams(request)
    key = request.path_params["key"]
    body = view_model(
        key, api.feed, api.history.worked, api.clock(), task_prefix(api.feed), partial(stream_position, api)
    )
    return Encoded(body, None)


@answers("view_rows")
def level_rows(request: Request) -> Encoded:
    api = seams(request)
    return Encoded(machine_rows(request.path_params["machine"], api.feed, partial(stream_position, api)), None)


@answers("view_rows")
def trace_rows(request: Request) -> Encoded:
    api = seams(request)
    return Encoded(task_rows(request.path_params["task"], api.feed, partial(stream_position, api)), None)


routes: list[ApiRoute] = [
    ReadRoute("/views/{id}", view, op=Op("The GraphQL document a view stores", BODIES["view"])),
    ReadRoute(
        "/views/{key}/model",
        model,
        op=Op("A view's model", BODIES["view_model"]),
    ),
    ReadRoute(
        "/views/star-map/machines/{machine}/model",
        level_rows,
        op=Op("The rows a Star Map level opened on a machine draws", BODIES["view_rows"]),
    ),
    ReadRoute(
        "/views/star-map/tasks/{task}/model",
        trace_rows,
        op=Op("One task's rows on every machine, each trail whole", BODIES["view_rows"]),
    ),
]
