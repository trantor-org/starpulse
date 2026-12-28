"""The route of `GET /api/v1/kanban` (`views.application.queries.kanban`)."""

from functools import partial
from typing import TYPE_CHECKING

from pydantic_core import from_json, to_json
from starlette.requests import Request

from starpulse.views.adapters.inbound.api import board
from starpulse.views.adapters.inbound.api.answering import answers, seams
from starpulse.views.adapters.inbound.api.machines import held_records
from starpulse.views.adapters.inbound.api.tasks import stream_position
from starpulse.views.adapters.inbound.compression import Encoded
from starpulse.views.application.commands.machines import record_inputs
from starpulse.views.application.queries.kanban import kanban
from starpulse.views.application.queries.record_reads_v1 import Machines
from starpulse.views.model.machine_shape import BOARD

if TYPE_CHECKING:  # annotation only
    from starpulse.views.adapters.inbound.api.routing import Api


def _machine(api: Api) -> bytes:
    """The Board's machine with no layout levels, which the Kanban draws none of, prepared once a machine version; `null`
    where neither the store nor the project's documents hold it."""
    services = api.services
    inputs = record_inputs(services.machines)  # before the record: a write between the two is prepared again
    held = api.kanban_machine
    if held is None or held[0] != inputs:
        machines = Machines(services.machines, api.feed, services.documents, retired=False)
        record = None
        if BOARD in machines.held:
            record = from_json(held_records(api, {BOARD: machines.held[BOARD]})[BOARD])
            record.pop("geometry", None)
        held = api.kanban_machine = (inputs, to_json(record))
    return held[1]


def answer(api: Api) -> bytes:
    """The read's body."""
    return kanban(
        api.feed,
        partial(stream_position, api),
        api.clock(),
        board.task_prefix(api.feed),
        partial(_machine, api),
    )


@answers("v1_kanban")
def read(request: Request) -> Encoded:
    return Encoded.if_accepted(answer(seams(request)), request.headers.get("accept-encoding"))
