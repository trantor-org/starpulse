"""The `Board` type's resolvers, and the `board` and `scheduler` queries."""

import asyncio
from contextlib import suppress
from functools import lru_cache
from typing import Any

import strawberry
from graphql import (
    GraphQLError,
    GraphQLSchema,
)
from pydantic_core import to_json

from starpulse.event_log.readmodel.hot_sql import Shape
from starpulse.views.adapters.inbound.api.board import task_prefix
from starpulse.views.adapters.inbound.api.graphql_runtime import _worker, board, query
from starpulse.views.adapters.inbound.api.graphql_selection import (
    _list_selection,
    _project,
    _splice,
    _Unplain,
)
from starpulse.views.adapters.inbound.api.scheduler import status_at
from starpulse.views.application.queries.jobs_read import read_jobs
from starpulse.views.model.board_layout import board_layout
from starpulse.views.model.machine_shape import drawn, prioritised


@query("scheduler")
async def _scheduler(info: strawberry.Info) -> dict:
    api = info.context["api"]
    if (scheduler := api.services.scheduler) is None:
        raise GraphQLError("this instance runs no scheduler")
    return await _worker(info, status_at, api, scheduler)


@query("board")
def _board() -> dict:
    return {}


@board("columns")
def _columns(info: strawberry.Info) -> list[dict]:
    return prioritised(s for s in info.context["feed"].machines["board"]["states"] if not s.get("hidden"))


@board("roles")
def _roles(info: strawberry.Info) -> dict:
    return info.context["feed"].roles.wire()


@board("taskPrefix")
def _task_prefix(info: strawberry.Info) -> str:
    return task_prefix(info.context["feed"])


@board("layout")
async def _layout(info: strawberry.Info) -> list[dict]:
    feed = info.context["feed"]
    return await _worker(info, board_layout, feed.machines, feed.roles.wire().get("lanes"))


def _machine_definitions(feed: Any, only: str | None) -> list[dict]:
    return [machine for machine in drawn(feed.machines) if only in (None, machine["name"])]


@lru_cache(maxsize=16)  # a feed's machines are fixed when it starts, so each selection of them is written once
def _definitions_array(feed: Any, schema: GraphQLSchema, shape: Shape, only: str | None) -> tuple[str, int]:
    kind = schema.type_map["Machine"]
    machines = [_project(kind, machine, shape) for machine in _machine_definitions(feed, only)]
    return to_json(machines).decode(), len(machines)


@board("machines")
def _machines(info: strawberry.Info, only: str | None = None) -> list[dict]:
    feed = info.context["feed"]
    if (shape := _list_selection(info)) is not None:
        with suppress(_Unplain, GraphQLError, TypeError, ValueError):  # the executor's path names what is wrong
            return _splice(info, *_definitions_array(feed, info._raw_info.schema, shape, only))
    return _machine_definitions(feed, only)


async def _runs(info: strawberry.Info) -> dict:
    """The jobs and the runs error, read once per query however many fields ask."""
    if "runs" not in info.context:
        info.context["runs"] = asyncio.ensure_future(_worker(info, read_jobs, info.context["feed"]))
    return await info.context["runs"]


async def _dags(info: strawberry.Info) -> list[dict]:
    return (await _runs(info))["dags"]


board("dags")(_dags)


@board("error")
async def _runs_error(info: strawberry.Info) -> str | None:
    return (await _runs(info))["error"]
