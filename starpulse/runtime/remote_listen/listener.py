"""The `remote-mcp` child of `serve`: the board's MCP endpoint for Claude's cloud sessions, on a loopback listener of
its own.

A tunnel that publishes it reaches it from loopback, so it grants nothing on a caller's address: every request carries
the bearer token of `STARPULSE_REMOTE_MCP_TOKEN`. It serves the direction tools alone, its creates hold no task and
enter no lane past the entry lanes, and its writes name the `claude-cloud` harness. It calls the Page API over HTTP.
"""

import argparse
import asyncio
import hmac
import logging
import os
from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import Any

lazy from hypercorn.asyncio import serve
lazy from hypercorn.config import Config
lazy from starlette.responses import PlainTextResponse

from starpulse.contracts.requests.writer import CLOUD
from starpulse.machine_engine.model.board_lanes import status_key
from starpulse.runtime.supervising import launch
from starpulse.runtime.supervising.hold import watch_supervisor
lazy from starpulse.agent_tools.board import board_tools
lazy from starpulse.agent_tools.client import api_client
lazy from starpulse.agent_tools.serving import openapi_tools
lazy from starpulse.agent_tools.serving.mcp_server import LaneTools, Reads, lane_server

CHILD = "remote-mcp"
TOKEN_ENV = "STARPULSE_REMOTE_MCP_TOKEN"
#: Everything a cloud session may call. A tool the API gains is served here only once it is named.
_TOOLS = frozenset(
    {
        "board_tasks",
        "board_task",
        "board_briefs",
        "board_search",
        "board_milestones",
        "board_milestone",
        "board_docs",
        "board_doc",
        "board_milestone_create",
        "board_milestone_edit",
        "board_doc_create",
        "board_doc_edit",
        "board_create",
        "board_comment",
        "board_answer",
    }
)
#: Arguments of a write that hold a task, move another one or name its writer, left out of every served schema, so a
#: call naming one is refused.
_UNSERVED = frozenset({"claim", "blocks", "actor", "session", "harness"})


def command(port: int, served: Sequence[Any], tls: object, search_url: str | None) -> list[str]:
    """The `remote-mcp` child `serve` supervises, on loopback `port`, over the Page API listening at the socket name
    `served`, over TLS when `tls` is set."""
    host, api_port = served[:2]
    host = {"0.0.0.0": "127.0.0.1", "::": "::1"}.get(host, host)
    api = f"{'https' if tls else 'http'}://{f'[{host}]' if ':' in host else host}:{api_port}"
    search = ["--search-url", search_url] if search_url else []
    return [launch.interpreter(), "-m", "starpulse.runtime.remote_listen", "--port", str(port), "--api", api, *search]


def _served(tool: openapi_tools.ApiTool) -> openapi_tools.ApiTool:
    """`tool` as a cloud session is listed it."""
    if tool.method == "GET":
        return tool
    properties = {name: each for name, each in tool.schema["properties"].items() if name not in _UNSERVED}
    return replace(tool, schema={**tool.schema, "properties": properties})


def _entry_refusal(server: api_client.Server, status: str) -> str:
    """Why a cloud session may not file a task into `status`, else "": it files into a State the Board machine's initial
    State enters, the working one aside."""
    machine = api_client.read_json(server, "/api/v1/machines/board")
    working = api_client.read_json(server, "/api/v1/board")["roles"]["working"]
    initial = [state["id"] for state in machine["states"] if state.get("initial")]  # a list: a `from` may be one
    entered = {move["to"] for move in machine["transitions"] if move["from"] in initial} - {working}
    states = [state for state in machine["states"] if state["id"] in entered]
    names = [name for s in states for name in (s["id"], s.get("label", s["id"]), *s.get("aliases", []))]
    if status_key(status) in map(status_key, names):
        return ""
    lanes = ", ".join(state.get("label", state["id"]) for state in states) or "no named lane"
    return f"a cloud session files a task into {lanes}, not {status}"


def _tools(server: api_client.Server, environ: Mapping[str, str], search_url: str | None) -> LaneTools:
    reads = Reads()
    local = board_tools.tools(server, environ, search_url)

    def every() -> dict[str, openapi_tools.ApiTool]:
        document = reads.once("document", lambda: api_client.read_json(server, "/api/openapi"))
        return {tool.name: tool for tool in openapi_tools.api_tools(document, True, held=False) if tool.name in _TOOLS}

    def send(tool: openapi_tools.ApiTool, arguments: dict[str, Any]) -> tuple[int, Any]:
        status = arguments.get("status") if tool.name == "board_create" else None
        if status and (refused := _entry_refusal(server, status)):
            return 403, {"error": refused}
        # the whole tool, whose body names the harness the served schema leaves out
        return openapi_tools.send(server, every()[tool.name], arguments, environ)

    return LaneTools(
        None,
        dict,
        lambda: None,
        lambda body: (501, {}),  # only an exit tool writes through this, and no lane's is served
        api=lambda lane: [_served(tool) for tool in every().values()],
        send=send,
        local={name: tool for name, tool in local.items() if name in _TOOLS},
    )


class _Bearer:
    """Answers 401 to every request that does not carry the token, before any of it reaches the MCP server."""

    def __init__(self, app: Any, token: str) -> None:
        self._app, self._sent = app, f"Bearer {token}".encode()

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] == "http":
            headers = scope["headers"]
            if not hmac.compare_digest(dict(headers).get(b"authorization", b""), self._sent):
                await PlainTextResponse("Unauthorized", 401, {"WWW-Authenticate": "Bearer"})(scope, receive, send)
                return
            # nothing past here can format the token
            scope["headers"] = [(name, value) for name, value in headers if name != b"authorization"]
        await self._app(scope, receive, send)


def app(api: str, token: str, *, search_url: str | None, environ: Mapping[str, str]) -> Any:
    """The child's ASGI app, answering at `/mcp` for a request carrying `token`; `environ` names the Page API's own
    token when it asks for one."""
    own = {name: environ[name] for name in ("STARPULSE_TOKEN",) if name in environ}
    writing = {**own, "STARPULSE_HARNESS": CLOUD}
    tools = _tools(api_client.server_url(api, writing), writing, search_url)
    served = lane_server(tools, "").http_app(path="/mcp", stateless_http=True, host_origin_protection=False)
    served.add_middleware(_Bearer, token=token)
    return served


def main(argv: list[str] | None = None) -> None:
    logging.basicConfig(level=logging.INFO)
    parser = argparse.ArgumentParser(prog=CHILD, description="Serve cloud sessions' MCP endpoint for `serve`.")
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--api", required=True)
    parser.add_argument("--search-url")
    args = parser.parse_args(argv)
    if not (token := os.environ.pop(TOKEN_ENV, "")):
        parser.error(f"{TOKEN_ENV} is unset, and the endpoint is never served open")
    watch_supervisor()
    config = Config()
    config.bind = [f"127.0.0.1:{args.port}"]
    asyncio.run(serve(app(args.api, token, search_url=args.search_url, environ=os.environ), config))
