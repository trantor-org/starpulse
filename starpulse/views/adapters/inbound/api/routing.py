"""What every `/api` module is handed, and the modules in the order their routes match.

`api_routes` is the routes under `/api`, those of `/api/v1` among them; `metrics.routes` and `intake.routes` are the ones that are not.
"""

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import cached_property
from typing import TYPE_CHECKING

from starpulse.views.adapters.inbound.api import (
    admin,
    board,
    docs,
    incidents,
    jobs,
    machines,
    milestones,
    openapi,
    page_stream,
    policies,
    scheduler,
    sessions,
    tasks,
    v1,
    view_queries,
)
from starpulse.views.adapters.inbound.api.streams import Streams
from starpulse.views.adapters.inbound.api.table import ApiRoute
from starpulse.views.adapters.inbound.compression import Encoded
from starpulse.views.adapters.outbound.storage_metrics import Held
from starpulse.views.application.queries.view_model import KanbanDerivedValues, kanban_derived_body, star_map_counts

if TYPE_CHECKING:  # annotation only: a runtime import would put the scheduler in the Delivery worker's import closure
    from starpulse.board import NativeBoard
    from starpulse.board.model.board_feed import BoardFeed
    from starpulse.history.adapters.outbound.history import HistoryStore
    from starpulse.views.adapters.inbound.snapshots import Snapshots
    from starpulse.views.ports.services import Services


@dataclass
class Api:
    """The seams the routes are made over. `build` is the page build's id, which the `health` stream sends on connect;
    `page_gauge` the page build's gauge for `/metrics`."""

    feed: BoardFeed
    history: HistoryStore
    snapshots: Snapshots
    board: NativeBoard
    services: Services
    clock: Callable[[], float] = time.time
    build: Callable[[], str | None] = lambda: None
    page_gauge: Callable[[], str] | None = None
    #: Each machine's last answered record by name, with the `record_inputs` it was built from.
    machine_records: dict[str, tuple[object, Encoded]] = field(default_factory=dict, init=False)

    @cached_property
    def exposition(self) -> Held[Encoded]:
        """The `/metrics` page, and its gzip made with it: one render per `scrape_cache_s`, else one per scrape."""
        from starpulse.views.adapters.inbound.api.metrics import render  # metrics imports this module's seams

        return Held(lambda: Encoded.of(render(self).encode()), self.services.scrape_cache_s)

    @cached_property
    def kanban(self) -> KanbanDerivedValues:
        """The Kanban's derived values, which the Tasks stream of every viewer of the Kanban shares."""
        build = lambda: kanban_derived_body(self.feed, self.history.worked, self.clock())  # noqa: E731
        return KanbanDerivedValues(build, self.snapshots.position)

    @cached_property
    def star_map(self) -> KanbanDerivedValues:
        """The Star Map's counts, which the Tasks stream of every viewer of the Star Map shares."""
        build = lambda: star_map_counts(self.feed, self.history.worked, self.clock())  # noqa: E731
        return KanbanDerivedValues(build, self.snapshots.position)

    @cached_property
    def streams(self) -> Streams:
        return Streams(self.feed, self.snapshots, self.build, self.services.ready, self.clock)


def api_routes(api: Api) -> list[ApiRoute]:
    """Every route under `/api`, a resource at a time. Within a resource a more specific path comes before the one
    that also matches it."""
    return [
        *board.routes(api),
        *scheduler.routes(api),
        *tasks.routes(api),
        *machines.routes(api),
        *policies.routes(api),
        *milestones.routes(api),
        *docs.routes(api),
        *jobs.routes,
        *admin.routes(api),
        *incidents.routes(api),
        *sessions.routes(api),
        *page_stream.routes(api),
        *view_queries.routes,
        *openapi.routes,
        *v1.routes(api),
    ]
