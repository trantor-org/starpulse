"""The `tasks` subscription: the stream of task changes the server announces after a position."""

import json
import urllib.error
import urllib.request
from collections.abc import Iterator
from typing import Any

from starpulse.cli import agent_wire

__all__ = ["Reread", "frames", "machine_names", "watch"]

#: Seconds `watch` waits for the next byte: the server pings every 15, so a longer silence is a server that is gone.
_STREAM_TIMEOUT_S = 45.0
_TASK_CHANGES = """subscription ($from: Int!) { tasks(from: $from) {
  id machine task { id: key title state } settled { id state at title labels } machineTask { machine id title task }
} }"""


class Reread(Exception):
    """The server no longer holds the deltas after the position asked for (its 410 `REREAD`): read the tasks again."""


def frames(base: str, position: int) -> Iterator[dict[str, Any] | None]:
    """Each `tasks` change after `position`, and None for each keep-alive comment, which the server sends once
    it has replayed what it missed and again while idle; the stream's end is an error, and its 410 `Reread`."""
    body = json.dumps({"query": _TASK_CHANGES, "variables": {"from": position}}).encode()
    headers = {**agent_wire.auth(base), "Content-Type": "application/json", "Accept": "text/event-stream"}
    try:
        with urllib.request.urlopen(
            urllib.request.Request(f"{base}/graphql", data=body, headers=headers, method="POST"),
            timeout=_STREAM_TIMEOUT_S,
        ) as resp:
            name = ""
            for raw in resp:
                line = raw.decode().rstrip("\r\n")
                if line.startswith(":"):
                    yield None
                elif line.startswith("event: "):
                    name = line.removeprefix("event: ")
                elif line.startswith("data: ") and name == "next":
                    change = json.loads(line.removeprefix("data: "))
                    if errors := change.get("errors"):
                        raise agent_wire.CliError("unavailable", f"{base} /graphql: {errors[0].get('message')}")
                    yield change["data"]["tasks"]
    except urllib.error.HTTPError as exc:  # before OSError, which it subclasses
        if exc.code == 410:
            raise Reread from exc
        if isinstance(base, agent_wire.Server) and (refusal := base.refusal(exc.code, None)):
            raise refusal from exc
        raise agent_wire.CliError(
            "unavailable", f"{base} answered {exc.code} for /graphql: is it a StarPulse server?"
        ) from exc
    except (OSError, ValueError) as exc:
        raise agent_wire.CliError("unavailable", f"cannot read StarPulse's changes at {base}: {exc}") from exc
    raise agent_wire.CliError("unavailable", f"{base} closed the change stream")


def machine_names(base: str) -> list[str]:
    drawn = agent_wire.graphql(base, "query { board { machines { name } } }", {})["board"]["machines"]
    return [machine["name"] for machine in drawn]


def watch(base: str, machine: str | None = None, task: str | None = None) -> Iterator[dict[str, Any]]:
    """One `{event: "task", data}` per task change announced after the position the tasks are read at, with `data` the
    `tasks` change; `machine` keeps the changes on that machine and `task` that task's. Ends only by raising."""
    drawn = machine_names(base)
    if machine and machine not in drawn:
        raise agent_wire.CliError("not_found", f"{machine} is not a machine; the server draws {', '.join(drawn)}")
    position = agent_wire.graphql(base, "query { tasks { position } }", {})["tasks"]["position"]
    for change in filter(None, frames(base, position)):
        if machine in (None, change["machine"]) and task in (
            None,
            change["id"],
            (change.get("machineTask") or {}).get("task"),
        ):
            yield {"event": "task", "data": change}
