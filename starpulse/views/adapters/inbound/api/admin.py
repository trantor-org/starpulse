"""Admin's settings.

- `GET /api/admin`: every setting the Admin view governs.
- `PUT /api/admin`: change any of them, naming only the fields that change; it answers them all.

- `GET /api/admin/adapters`: every adapter the server knows, enabled or not, with its settings.
- `GET /api/admin/adapters/{name}`: one adapter (404 for a name that is no adapter here).
- `PUT /api/admin/adapters/{name}`: enable, disable or configure one: `enabled`, and `settings` when they change (422 for
  a setting it cannot run, a secret named by a value instead of an environment variable's name, nothing stored). It
  opens or closes the adapter's route and consumers at once where the server runs them.

`PATCH /api/v1/admin` and `/api/v1/admin/adapters/{name}` take what those PUTs take and answer the whole record with its
`etag`.

The scheduler's readings are `GET /api/scheduler`'s and its event stream's.
"""

from typing import TYPE_CHECKING

from starlette.requests import Request

from starpulse.contracts.api.declared import BODIES, Op
from starpulse.contracts.api.dto.adapters import AdapterConfig, AdapterConfigs, AdapterDocument
from starpulse.contracts.api.dto.admin import Admin
from starpulse.contracts.api.dto.errors import NoAdapterConfig, NoScheduler
from starpulse.contracts.api.dto.v1 import AdapterConfigV1, AdminV1
from starpulse.views.adapters.inbound.api.answering import answers, client, seams
from starpulse.views.adapters.inbound.api.table import ApiRoute, ReadRoute, WriteRoute
from starpulse.views.adapters.inbound.api.writing import etagged, model_body, returned, whole
from starpulse.views.application.commands.adapters import adapter_record, adapters_list, put_adapter
from starpulse.views.application.commands.settings import admin as admin_command

if TYPE_CHECKING:  # annotation only
    from starpulse.views.adapters.inbound.api.routing import Api


@answers("admin")
def status(request: Request) -> Admin:
    services = seams(request).services
    return admin_command(client(request), "GET", b"", services.scheduler, services.display)


@answers("adapters")
def adapters(request: Request) -> AdapterConfigs:
    return adapters_list(seams(request).services.adapters)


@answers("adapter")
def adapter(request: Request) -> AdapterConfig:
    return adapter_record(request.path_params["name"], seams(request).services.adapters)


def routes(api: Api) -> list[ApiRoute]:
    services = api.services

    def change(request: Request) -> Admin:
        return admin_command(client(request), "PUT", whole(request), services.scheduler, services.display)

    def configure(request: Request) -> AdapterConfig:
        return put_adapter(model_body(request, AdapterDocument), request.path_params["name"], services.adapters)

    def change_v1(request: Request) -> AdminV1:
        return etagged(AdminV1, change(request).model_dump(), exclude={"pauses", "etag"})

    def configure_v1(request: Request) -> AdapterConfigV1:
        return etagged(AdapterConfigV1, configure(request).model_dump(), include={"enabled", "settings"})

    return [
        WriteRoute(
            "/v1/admin",
            ("PATCH",),
            returned("v1_admin", change_v1),
            op=Op("Change any of Admin's settings, naming only those; it answers them all", BODIES["v1_admin"], Admin),
        ),
        WriteRoute(
            "/v1/admin/adapters/{name}",
            ("PATCH",),
            returned("v1_adapter", configure_v1),
            op=Op("Enable, disable or configure an adapter", BODIES["v1_adapter"], AdapterDocument),
        ),
        ReadRoute(
            "/admin",
            status,
            op=Op(
                "Admin's settings: autopilot, the scheduler's harness, quiet hours and limits, pauses, theme and prefs",
                BODIES["admin"],
                bare=NoScheduler,
            ),
        ),
        WriteRoute(
            "/admin",
            ("PUT",),
            returned("admin", change),
            op=Op("Change any of Admin's settings, naming only those; it answers them all", BODIES["admin"], Admin),
        ),
        ReadRoute(
            "/admin/adapters",
            adapters,
            op=Op("Every adapter and whether it runs", BODIES["adapters"], bare=NoAdapterConfig),
        ),
        ReadRoute("/admin/adapters/{name}", adapter, op=Op("One adapter's settings", BODIES["adapter"])),
        WriteRoute(
            "/admin/adapters/{name}",
            ("PUT",),
            returned("adapter", configure),
            op=Op("Enable, disable or configure an adapter", BODIES["adapter"], AdapterDocument),
        ),
    ]
