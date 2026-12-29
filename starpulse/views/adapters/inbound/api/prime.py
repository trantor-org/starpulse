"""The page's opening reads, answered once as a server starts."""

import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from functools import partial

from starpulse.contracts.api.dto.v1.tasks import TaskListRequestV1
from starpulse.event_log.schema.stamps import iso
from starpulse.views.adapters.inbound.api.machines import held_drawing, held_record, held_records
from starpulse.views.adapters.inbound.api.routing import Api
from starpulse.views.application.queries.machine_rows import EVERY, rows_of_machine
from starpulse.views.application.queries.record_reads_v1 import Machines
from starpulse.views.application.queries.task.list_v1 import TaskViews
from starpulse.views.model.machine_shape import BOARD


def prime(api: Api) -> None:
    """Answer the reads the page opens with (`web/index.html`) and keep only what a request would: the machine records
    and the Board's drawing, the store's connections, its compiled SQL and what the sessions read keeps of the
    transcripts. The first viewer would otherwise wait for each of them."""
    day = iso(time.time() - 86_400)
    reads: list[Callable[[], object]] = [partial(rows_of_machine, EVERY, (), api.feed, lambda: 0, open_only=True)]
    if api.services.sessions:  # its first read lists every transcript directory
        reads.append(partial(api.services.sessions, None))
    views = TaskViews(api.feed, api.board.read_owned, api.board.comments_of, api.history.engine, api.board.read_full)
    for kept in ("", f'completedOn >= "{day}"', f'archivedOn >= "{day}"'):
        asked = TaskListRequestV1(pageSize=250, filter=kept)
        reads.append(partial(views.page, asked, lambda: 0, lambda _: None, nullcontext))
    # at once, as the page sends them: each opens a connection
    with ThreadPoolExecutor(len(reads), "prime") as together:
        answered = [together.submit(read) for read in reads]
    for read in answered:
        read.result()
    services = api.services
    held = Machines(services.machines, api.feed, services.documents, retired=False).held
    held_records(api, held)
    if BOARD in held:
        held_record(api, BOARD)
        held_drawing(api, BOARD)
