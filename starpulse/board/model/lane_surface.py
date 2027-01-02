"""What a lane lets its holder call: its typed exit tools and whether a session works in it, read off the Board machine."""

from collections.abc import Mapping
from dataclasses import asdict, dataclass
from typing import Any

from pydantic import BaseModel

from starpulse.contracts.requests.tool_arguments import NoArguments, ParkArguments, schema_of
from starpulse.machine_engine.model.state_roles import StateRoles

__all__ = ["ExitTool", "LaneSurface", "arguments_of", "lanes_of", "surface"]


@dataclass(frozen=True)
class ExitTool:
    name: str
    event: str
    #: The lane the event's route leads to.
    to: str
    schema: dict[str, Any]


@dataclass(frozen=True)
class LaneSurface:
    tools: tuple[str, ...] = ()
    exits: tuple[ExitTool, ...] = ()


_NAMES = {
    "REVIEW": "board_review",
    "PARK_ON_CRITERIA": "board_park",
    "PARK_ON_TASK": "board_park",
}
#: The events whose agent writer is a verb tool (`board_ask`), served beside the API's writes rather than as a lane exit.
_VERB_EVENTS = {"DEFER"}
#: The exit tools that take arguments; any other takes none.
_ARGUMENTS: dict[str, type[BaseModel]] = {"board_park": ParkArguments}


def arguments_of(name: str) -> type[BaseModel]:
    """The model the exit tool `name`'s arguments are validated against, and its input schema is made from."""
    return _ARGUMENTS.get(name, NoArguments)


def surface(machine: Mapping[str, Any], lane: str) -> LaneSurface:
    """An exit tool for each event an agent may fire from `lane`, in the structured machine record `machine`."""
    leaving: dict[str, str] = {}
    for route in machine["transitions"]:
        if lane in ([route["from"]] if isinstance(route["from"], str) else route["from"]):
            leaving.setdefault(route["event"], route["to"])
    exits: dict[str, ExitTool] = {}
    for writer in machine["writers"]:
        if writer["actor"] == "agent" and writer["event"] in leaving and writer["event"] not in _VERB_EVENTS:
            name = _NAMES.get(writer["event"], f"board_{writer['event'].lower()}")
            exits.setdefault(
                name, ExitTool(name, writer["event"], leaving[writer["event"]], schema_of(arguments_of(name)))
            )
    allowed = next((state.get("tools", ()) for state in machine["states"] if state["id"] == lane), ())
    return LaneSurface(tools=tuple(allowed), exits=tuple(exits.values()))


def lanes_of(machine: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """Each lane's surface as the JSON `/api/v1/machines` serves, by lane name. `worked` is false where no session works a
    task: where it starts, where its work is done and where it is settled."""
    roles = StateRoles.of_drawn({**machine, **machine.get("layout", {})})  # the served record holds `rests` there
    unworked = {roles.initial, roles.final, roles.resting_end}
    return {
        lane: {**asdict(surface(machine, lane)), "worked": lane not in unworked}
        for lane in (state["id"] for state in machine["states"])
    }
