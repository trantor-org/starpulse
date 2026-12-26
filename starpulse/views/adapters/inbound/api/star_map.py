"""`GET /api/v1/starMap` (`shape`): the open tasks, the tasks archived in the last 24 hours, the open tasks' machine
rows, the machines with the Board's layouts nearest the canvas's `shape`, and the stream `position` it was all read at."""

from functools import partial
from typing import TYPE_CHECKING

from pydantic_core import from_json
from starlette.requests import Request

from starpulse.contracts.api.dto.v1 import StarMapRequestV1
from starpulse.views.adapters.inbound.api import board
from starpulse.views.adapters.inbound.api.answering import answers, query, seams
from starpulse.views.adapters.inbound.api.machines import held_records
from starpulse.views.adapters.inbound.api.tasks import stream_position
from starpulse.views.adapters.inbound.compression import Encoded, accepts_gzip
from starpulse.views.application.commands.guard import checked_query
from starpulse.views.application.commands.machines import record_inputs
from starpulse.views.application.queries.record_reads_v1 import Machines
from starpulse.views.application.queries.star_map import drawn_machines, machines_of, star_map

if TYPE_CHECKING:  # annotation only
    from starpulse.views.adapters.inbound.api.routing import Api


def _machines(api: Api, canvas: float) -> bytes:
    """The machines for a canvas of shape `canvas`, prepared once a machine version and set of layouts."""
    services = api.services
    inputs = record_inputs(services.machines)  # before the records: a write between the two is prepared again
    held = api.star_map_machines
    if held is None or held[0] != inputs:
        machines = Machines(services.machines, api.feed, services.documents, retired=False)
        found = held_records(api, {name: machines.held[name] for name in sorted(machines.held)})
        held = api.star_map_machines = (inputs, {name: from_json(record) for name, record in found.items()}, {})
    _, records, prepared = held
    shapes = drawn_machines(records, canvas)
    if shapes not in prepared:
        prepared[shapes] = machines_of(records, shapes)
    return prepared[shapes]


def answer(api: Api, canvas: float) -> bytes:
    """The read's body for a canvas of shape `canvas`."""
    return star_map(
        api.feed,
        partial(stream_position, api),
        api.clock(),
        board.task_prefix(api.feed),
        partial(_machines, api, canvas),
    )


@answers("v1_star_map")
def read(request: Request) -> Encoded:
    api = seams(request)
    asked = checked_query(StarMapRequestV1, query(request))
    body = answer(api, asked.shape)
    return Encoded.of(body) if accepts_gzip(request.headers.get("accept-encoding")) else Encoded(body, None)
