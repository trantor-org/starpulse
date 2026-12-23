"""The page's opening reads, answered once as a server starts."""

import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from functools import partial

from starpulse.contracts.api.dto.requests import TaskListRequest
from starpulse.contracts.stamps import utc
from starpulse.views.adapters.inbound.api.machines import held_record
from starpulse.views.adapters.inbound.api.routing import Api
from starpulse.views.application.commands.machines import machines_list
from starpulse.views.application.queries.machine_rows import EVERY, rows_of_machine
from starpulse.views.application.queries.task_list import task_list


def prime(api: Api) -> None:
    """Answer the reads the page opens with (`web/index.html`) and keep only what a request would: the machine records,
    the store's connections, its compiled SQL and what the sessions read keeps of the transcripts. The first viewer would
    otherwise wait for each of them."""
    day = utc(time.time() - 86_400)
    reads: list[Callable[[], object]] = [partial(rows_of_machine, EVERY, (), api.feed, lambda: 0, open_only=True)]
    if api.services.sessions:  # its first read lists every transcript directory
        reads.append(partial(api.services.sessions, None))
    for asked in (
        TaskListRequest(limit=250),
        TaskListRequest(limit=250, completeTime=day),
        TaskListRequest(limit=250, archiveTime=day),
    ):
        reads.append(
            partial(
                task_list,
                asked,
                api.feed,
                time.time(),
                position=lambda: 0,
                rows=lambda _: None,
                phase=nullcontext,
            )
        )
    # at once, as the page sends them: each opens a connection
    with ThreadPoolExecutor(len(reads), "prime") as together:
        answered = [together.submit(read) for read in reads]
    services = api.services
    listed = machines_list({"limit": ["250"]}, services.machines, api.feed.machines, services.documents)
    for machine in listed.items:
        held_record(api, machine.name)
    for read in answered:
        read.result()
