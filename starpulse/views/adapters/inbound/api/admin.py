"""Admin's settings.

- `GET /api/admin`: every setting the Admin view governs.
- `PUT /api/admin`: change any of them, naming only the fields that change; it answers them all.

The scheduler's readings are the GraphQL `scheduler` query's and its `scheduler` subscription's.
"""

from typing import TYPE_CHECKING

from starlette.requests import Request

from starpulse.contracts.api.declared import BODIES, Op
from starpulse.contracts.api.dto.admin import Admin
from starpulse.views.adapters.inbound.api.answering import answers, client, seams
from starpulse.views.adapters.inbound.api.table import ApiRoute, ReadRoute, WriteRoute
from starpulse.views.adapters.inbound.api.writing import returned, whole
from starpulse.views.application.commands.settings import admin as admin_command

if TYPE_CHECKING:  # annotation only
    from starpulse.views.adapters.inbound.api.routing import Api


@answers("admin")
def status(request: Request) -> Admin:
    services = seams(request).services
    return admin_command(client(request), "GET", b"", services.scheduler, services.display)


def routes(api: Api) -> list[ApiRoute]:
    services = api.services

    def change(request: Request) -> Admin:
        return admin_command(client(request), "PUT", whole(request), services.scheduler, services.display)

    return [
        ReadRoute(
            "/admin",
            status,
            op=Op(
                "Admin's settings: autopilot, the scheduler's harness, quiet hours and limits, pauses, theme and prefs",
                BODIES["admin"],
            ),
        ),
        WriteRoute(
            "/admin",
            ("PUT",),
            returned("admin", change),
            op=Op("Change any of Admin's settings, naming only those; it answers them all", BODIES["admin"], Admin),
        ),
    ]
