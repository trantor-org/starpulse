"""What every GraphQL type module shares: the resolver registries it fills and the worker-thread hops a read runs on."""

import asyncio
import time
from collections.abc import Callable
from functools import partial
from typing import Any

import strawberry
from anyio import to_thread

from starpulse.contracts.api.dto.task_graph import (
    GraphBoard,
    GraphTask,
    Occurrence,
    PullRequest,
    TaskPage,
)

#: The resolver of each field a type answers, by the type's model: `Types` attaches them to the Strawberry fields.
_RESOLVERS: dict[type, dict[str, Callable[..., Any]]] = {
    model: {} for model in (GraphTask, TaskPage, Occurrence, PullRequest, GraphBoard)
}
_QUERY: dict[str, Callable[..., Any]] = {}


def _on(resolvers: dict[str, Callable[..., Any]]) -> Callable[[str], Callable[[Any], Any]]:
    def named(name: str) -> Callable[[Any], Any]:
        def register(resolver: Any) -> Any:
            resolvers[name] = resolver
            return resolver

        return register

    return named


query = _on(_QUERY)
task = _on(_RESOLVERS[GraphTask])
task_list = _on(_RESOLVERS[TaskPage])
occurrence = _on(_RESOLVERS[Occurrence])
pull_request = _on(_RESOLVERS[PullRequest])
board = _on(_RESOLVERS[GraphBoard])


async def _worker(info: strawberry.Info, call: Any, *args: Any) -> Any:
    sent = time.perf_counter()
    phases: list[tuple[float, float]] = info.context.setdefault("phases", [])

    def run() -> Any:
        began = time.perf_counter()
        try:
            return call(*args)
        finally:  # a list append is atomic across the threads; the request's span sums the hops' waits and runs
            phases.append((began - sent, time.perf_counter() - began))

    return await to_thread.run_sync(run, limiter=info.context["workers"])


def _together(info: strawberry.Info, call: Any, *args: Any) -> asyncio.Future[Any]:
    """`call` on a worker thread, sharing one hop with every other call asked for before the loop starts that hop: a hop
    a read costs more CPU than a one-task read's own work."""
    if (queued := info.context.get("queued")) is None:
        queued = info.context["queued"] = []
        info.context["hop"] = asyncio.ensure_future(_hop(info))
    queued.append(partial(call, *args))
    return asyncio.ensure_future(_shared(info.context["hop"], len(queued) - 1))


async def _hop(info: strawberry.Info) -> list[tuple[Any, Exception | None]]:
    calls = info.context.pop("queued")
    return await _worker(info, lambda: [_outcome(call) for call in calls])


def _outcome(call: Callable[[], Any]) -> tuple[Any, Exception | None]:
    try:
        return call(), None
    except Exception as error:  # raised to its own caller alone, so the others sharing the hop still answer
        return None, error


async def _shared(hop: asyncio.Future[list[tuple[Any, Exception | None]]], at: int) -> Any:
    value, error = (await hop)[at]
    if error is not None:
        raise error
    return value
