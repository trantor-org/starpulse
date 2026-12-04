"""Machines, in the structured shape: states, transitions, writers and launches as rows, links both ways.

- `GET /api/machines`: a page of the declared machines by name (`offset`, `limit`, `name`): `items`, `total`.
- `GET /api/machines/{name}`: one machine's definition and the `hash` of its stored version; the Board's also holds
  the governing policy rows, and its `hash` covers the stored ones, so a change to either makes a `base` stale.
- `POST /api/machines`: add a machine to the store, with its policy rows (201; 409 taken; 422 bad definition).
- `PUT /api/machines/{name}`: write a new version over a `base` hash, with its policy rows (409 stale base or stranded
  task; 404 unknown; 422 bad).
- `DELETE /api/machines/{name}`: archive a machine, keeping every version (409 for the Board's or a submachine).
- `POST /api/machines/batch`: many of those three writes in order, one result or refusal each.
"""

from typing import TYPE_CHECKING
from urllib.parse import parse_qs

from pydantic import BaseModel
from starlette.requests import Request
from starlette.responses import Response

from starpulse.contracts.api.dto.machine_definition import MachineRecord
from starpulse.contracts.api.dto.requests import MachineBatchRequest
from starpulse.views.adapters.inbound.api.answering import answer, reading, seams
from starpulse.views.adapters.inbound.api.table import ApiRoute, ReadRoute, WriteRoute
from starpulse.views.adapters.inbound.api.writing import returned, whole
from starpulse.views.application.commands.guard import checked
from starpulse.views.application.commands.machines import (
    batch_machines,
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
def listed(request: Request) -> Response:
    services = seams(request).services
    asked = parse_qs(request.url.query, keep_blank_values=True)  # a blank or valueless parameter is still refused
    page = machines_list(asked, services.documents, services.machines)
    return answer(request, encode("machines", page), 200)


@reading
def record(request: Request) -> Response:
    services = seams(request).services
    found = machine_record(request.path_params["name"], services.documents, services.policies, services.machines)
    return answer(request, encode("machine", found), 200)


def _body[M: BaseModel](request: Request, model: type[M]) -> M:
    """The request's whole body as `model`, strictly; raises its 422."""
    raw = whole(request)
    return checked(model, lambda: model.model_validate_json(raw, strict=True))


def routes(api: Api) -> list[ApiRoute]:
    store, documents = api.services.machines, api.services.documents

    def created(request: Request) -> object:
        return create_machine(_body(request, MachineRecord), documents, store)

    def put(request: Request) -> object:
        return put_machine(_body(request, MachineRecord), request.path_params["name"], documents, store)

    def archived(request: Request) -> object:
        return delete_machine(request.path_params["name"], store)

    def batched(request: Request) -> object:
        return batch_machines(_body(request, MachineBatchRequest), documents, store)

    return [
        ReadRoute("/machines", listed, frozenset({"offset", "limit", "name"})),
        ReadRoute("/machines/{name}", record),
        WriteRoute("/machines", ("POST",), returned("machine_create", created, 201)),
        WriteRoute("/machines/batch", ("POST",), returned("machine_batch", batched)),
        WriteRoute("/machines/{name}", ("PUT",), returned("machine_put", put)),
        WriteRoute("/machines/{name}", ("DELETE",), returned("machine_retire", archived)),
    ]
