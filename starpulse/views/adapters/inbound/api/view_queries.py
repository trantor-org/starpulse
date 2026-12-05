"""`GET /api/views/{id}`: the one GraphQL document a view stores in `starpulse.toml`, which its page sends to `/graphql`."""

from starlette.requests import Request

from starpulse.contracts.api.declared import BODIES, Op
from starpulse.contracts.api.dto.errors import refusal
from starpulse.contracts.api.dto.graphql import ViewShown
from starpulse.views.adapters.inbound.api.answering import answers, seams
from starpulse.views.adapters.inbound.api.table import ApiRoute, ReadRoute


@answers("view")
def view(request: Request) -> ViewShown:
    name = request.path_params["id"]
    query = seams(request).services.views.get(name)
    if query is None:
        raise refusal(404, {"error": f"no view named {name}"})
    return ViewShown(name=name, query=query)


routes: list[ApiRoute] = [ReadRoute("/views/{id}", view, op=Op("The GraphQL document a view stores", BODIES["view"]))]
