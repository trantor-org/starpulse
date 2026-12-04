"""Machines, in the structured shape: states, transitions, writers and launches as rows, links both ways.

- `POST /api/machines`: a page of the declared machines by name (`offset`, `limit`, `filter.name`): `items`, `total`.
- `GET /api/machines/{name}`: one machine's definition and the `hash` of its stored version; the Board's also holds
  the governing policy rows, and its `hash` covers the stored ones, so a change to either makes a `base` stale.
- `PUT /api/machines`: add a machine to the store, with its policy rows (201; 409 taken; 422 bad definition).
- `PUT /api/machines/{name}`: write a new version over a `base` hash, with its policy rows (409 stale base or stranded
  task; 404 unknown; 422 bad).
- `DELETE /api/machines/{name}`: retire a machine, keeping every version (409 for the Board's or a submachine).
"""

from typing import TYPE_CHECKING

from starlette.requests import Request
from starlette.responses import Response

from starpulse.views.adapters.inbound.api.answering import answer, client, reading, seams
from starpulse.views.adapters.inbound.api.table import ApiRoute, ReadRoute, WriteRoute
from starpulse.views.adapters.inbound.api.writing import written, whole, whole_body
from starpulse.views.application.commands.machines import (
    create_machine,
    delete_machine,
    machine_record,
    machines_list,
    put_machine,
)
from starpulse.views.model.encoding import encode

if TYPE_CHECKING:  # annotation only
    from starpulse.views.adapters.inbound.api.routing import Api


@reading
def record(request: Request) -> Response:
    api = seams(request)
    services = api.services
    status, body = machine_record(request.path_params["name"], services.documents, services.policies, services.machines)
    return answer(request, encode("machine", body), status)


def routes(api: Api) -> list[ApiRoute]:
    store, documents = api.services.machines, api.services.documents
    return [
        ReadRoute("/machines/{name}", record),
        WriteRoute(
            "/machines",
            ("POST",),
            written("machines", whole_body(lambda client, raw: machines_list(client, raw, documents, store))),
        ),
        WriteRoute("/machines", ("PUT",), written("machine_create", whole_body(lambda who, raw: create_machine(who, raw, documents, store)))),
        WriteRoute(
            "/machines/{name}",
            ("PUT",),
            written("machine_put", lambda request: put_machine(client(request), whole(request), request.path_params["name"], documents, store)),
        ),
        WriteRoute(
            "/machines/{name}",
            ("DELETE",),
            written("machine_retire", lambda request: delete_machine(client(request), request.path_params["name"], store)),
        ),
    ]
