"""Machines, in the structured shape: states, transitions, writers and launches as rows, links both ways.

- `GET /api/machines`: a page of the machines by name (`offset`, `limit`, `name`): `items`, `total`.
- `GET /api/machines/{name}`: one machine's definition and the `hash` of its stored version; the Board's also holds
  the governing policy rows, and its `hash` covers the stored ones, so a change to either makes a `base` stale.
- `POST /api/machines`: add a machine to the store, with its policy rows (201; 409 taken; 422 bad definition).
- `PUT /api/machines/{name}`: write a new version over a `base` hash, with its policy rows (409 stale base or stranded
  task; 404 unknown; 422 bad).
- `DELETE /api/machines/{name}`: archive a machine, keeping every version (409 for the Board's or a submachine).
- `POST /api/machines/batch`: many of those three writes in order, one result or refusal each.
"""

from collections.abc import Mapping
from functools import partial
from typing import TYPE_CHECKING, Any

from starlette.requests import Request

from starpulse.contracts.api.declared import BODIES, Op
from starpulse.contracts.api.dto.machine_definition import MachineRecord
from starpulse.contracts.api.dto.pages import MachinePage
from starpulse.contracts.api.dto.requests import MachineBatchRequest, MachineRowsRequest
from starpulse.views.adapters.inbound.api.answering import answers, query, seams
from starpulse.views.adapters.inbound.api.table import ApiRoute, ReadRoute, WriteRoute
from starpulse.views.adapters.inbound.api.tasks import stream_position
from starpulse.views.adapters.inbound.api.writing import model_body, returned
from starpulse.views.adapters.inbound.compression import Encoded
from starpulse.views.application.commands.guard import checked_query
from starpulse.views.application.commands.machines import (
    batch_machines,
    create_machine,
    delete_machine,
    machine_record,
    machine_records,
    machines_list,
    put_machine,
    record_inputs,
)
from starpulse.views.application.queries.machine_rows import rows_of_machine
from starpulse.views.model.encoding import encode

if TYPE_CHECKING:  # annotation only
    from starpulse.views.adapters.inbound.api.routing import Api


@answers("machines")
def listed(request: Request) -> MachinePage:
    api = seams(request)
    services = api.services
    return machines_list(query(request), services.machines, api.feed.machines, services.documents)


@answers("machine")
def record(request: Request) -> Encoded:
    return held_record(seams(request), request.path_params["name"])


def held_record(api: Api, name: str) -> Encoded:
    """The encoded record of the machine `name`, built again only when what it is built from changed."""
    services = api.services
    # Read before the record: a write between the two leaves older inputs held, so the next read builds it again.
    inputs = record_inputs(services.machines)
    held = api.machine_records.get(name)
    if held is None or held[0] != inputs:
        found = machine_record(name, services.machines, api.feed, services.documents)
        held = api.machine_records[name] = (inputs, Encoded.of(encode("machine", found)))
    return held[1]


def unchanged_record(api: Api, name: str) -> Encoded | None:
    """The record `held_record` holds for `name` while what it is built from is unchanged; None when it holds none."""
    held = api.machine_records.get(name)
    return held[1] if held and held[0] == record_inputs(api.services.machines) else None


def held_records(api: Api, known: Mapping[str, Mapping[str, Mapping[str, Any]]]) -> dict[str, bytes]:
    """The encoded record of each machine `known` names, beside the definitions it holds for it: those whose inputs
    changed are built again, together."""
    services = api.services
    inputs = record_inputs(services.machines)
    stale = [name for name in known if (held := api.machine_records.get(name)) is None or held[0] != inputs]
    for name, found in zip(stale, machine_records(stale, known, services.machines, api.feed), strict=True):
        api.machine_records[name] = (inputs, Encoded.of(encode("machine", found)))
    return {name: api.machine_records[name][1].body for name in known}


@answers("machine_rows")
def rows(request: Request) -> Encoded:
    api = seams(request)
    asked = query(request)
    tasks = asked.pop("task", [])
    opened = checked_query(MachineRowsRequest, {name: given for name, given in asked.items() if name == "open"}).open
    position = partial(stream_position, api)
    return Encoded(rows_of_machine(request.path_params["name"], tasks, api.feed, position, open_only=opened), None)


def routes(api: Api) -> list[ApiRoute]:
    store, documents = api.services.machines, api.services.documents

    def created(request: Request) -> object:
        return create_machine(model_body(request, MachineRecord), documents, store)

    def put(request: Request) -> object:
        return put_machine(model_body(request, MachineRecord), request.path_params["name"], documents, store)

    def archived(request: Request) -> object:
        return delete_machine(request.path_params["name"], store)

    def batched(request: Request) -> object:
        return batch_machines(model_body(request, MachineBatchRequest), documents, store)

    return [
        ReadRoute(
            "/machines",
            listed,
            frozenset({"offset", "limit", "name"}),
            op=Op("A page of the machines by name", BODIES["machines"]),
        ),
        ReadRoute(
            "/machines/{name}",
            record,
            op=Op("One machine's declared definition, the Board's with its policy rows", BODIES["machine"]),
        ),
        ReadRoute(
            "/machines/{name}/rows",
            rows,
            frozenset({"task", "open"}),
            op=Op(
                "The rows one machine holds, or with `-` every one but the Board's, narrowed by task or `open`, none with a trail",
                BODIES["machine_rows"],
                repeated=("task",),
                description="`open=true` keeps the rows of open Tasks alone: those neither archived nor done.",
            ),
        ),
        WriteRoute(
            "/machines",
            ("POST",),
            returned("machine_create", created, 201),
            op=Op("Add a machine to the store", BODIES["machine_create"], MachineRecord, status=("201",)),
        ),
        WriteRoute(
            "/machines/batch",
            ("POST",),
            returned("machine_batch", batched),
            op=Op("Apply many machine writes in order", BODIES["machine_batch"], MachineBatchRequest),
        ),
        WriteRoute(
            "/machines/{name}",
            ("PUT",),
            returned("machine_put", put),
            op=Op(
                "Write a machine's next version over the base named, with its policy rows",
                BODIES["machine_put"],
                MachineRecord,
            ),
        ),
        WriteRoute(
            "/machines/{name}",
            ("DELETE",),
            returned("machine_retire", archived),
            op=Op("Retire a machine, keeping every version", BODIES["machine_retire"]),
        ),
    ]
