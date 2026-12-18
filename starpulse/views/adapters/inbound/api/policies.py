"""Policies, each a named, versioned list of bindings, written whole.

- `GET /api/policies`: a page of the policies by name (`offset`, `limit`, `name`, `on`): `items`, `total`.
- `GET /api/policies/{name}`: one policy's governing version.
- `PUT /api/policies/{name}`: create or replace a policy whole, switching it on or off by its `on`; it governs at once
  (422 for a machine, event or state key that does not exist, with nothing stored).
- `DELETE /api/policies/{name}`: archive a policy, keeping every version.
"""

from typing import TYPE_CHECKING

from starlette.requests import Request

from starpulse.contracts.api.declared import BODIES, Op
from starpulse.contracts.api.dto.policy_definition import Policy, PolicyDocument, PolicyPage
from starpulse.views.adapters.inbound.api.answering import answers, query, seams
from starpulse.views.adapters.inbound.api.table import ApiRoute, ReadRoute, WriteRoute
from starpulse.views.adapters.inbound.api.writing import model_body, returned
from starpulse.views.application.commands.policies import delete_policy, policies_list, policy_record, put_policy

if TYPE_CHECKING:  # annotation only
    from starpulse.views.adapters.inbound.api.routing import Api


@answers("policies")
def listed(request: Request) -> PolicyPage:
    return policies_list(query(request), seams(request).services.policy_registry)


@answers("policy")
def record(request: Request) -> Policy:
    return policy_record(request.path_params["name"], seams(request).services.policy_registry)


def routes(api: Api) -> list[ApiRoute]:
    services = api.services
    registry = services.policy_registry

    def put(request: Request) -> object:
        body, name = model_body(request, PolicyDocument), request.path_params["name"]
        return put_policy(body, name, services.documents, services.machines, registry, services.forge_machines)

    def archived(request: Request) -> object:
        return delete_policy(request.path_params["name"], registry)

    return [
        ReadRoute(
            "/policies",
            listed,
            frozenset({"offset", "limit", "name", "on"}),
            op=Op("A page of the policies by name", BODIES["policies"]),
        ),
        ReadRoute("/policies/{name}", record, op=Op("One policy's governing version", BODIES["policy"])),
        WriteRoute(
            "/policies/{name}",
            ("PUT",),
            returned("policy_put", put),
            op=Op("Create or replace a policy whole", BODIES["policy_put"], PolicyDocument),
        ),
        WriteRoute(
            "/policies/{name}",
            ("DELETE",),
            returned("policy_retire", archived),
            op=Op("Archive a policy, keeping every version", BODIES["policy_retire"]),
        ),
    ]
