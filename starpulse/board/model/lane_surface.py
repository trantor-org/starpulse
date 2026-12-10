"""What a lane lets its holder call: its typed exit tools, read off the Board machine's transitions and writers."""

from collections.abc import Mapping
from dataclasses import asdict, dataclass
from typing import Any

__all__ = ["ExitTool", "LaneSurface", "lanes_of", "surface"]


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
    skill: str | None = None


_NAMES = {
    "REVIEW": "board_review",
    "PARK_ON_CRITERIA": "board_park",
    "PARK_ON_TASK": "board_park",
    "DEFER": "board_defer",
}
_TEXT = {"type": "string", "pattern": r"\S"}
_SCHEMAS: dict[str, dict[str, Any]] = {
    "board_park": {
        "reason": {**_TEXT, "description": "what is outstanding, recorded with the move"},
        "until": {
            **_TEXT,
            "description": "TASK-<n> (or TASK-<n>#<criterion>) to wait for, else an alert or deploy event subject whose first arrival releases the task; to ask the operator instead, use board_defer",
        },
    },
    "board_defer": {
        "question": {
            **_TEXT,
            "description": "what happened. Blocker: <b>. Options: <a>; <b>. then the question only the operator can answer?",
        }
    },
}
_REQUIRED = {"board_park": ["reason", "until"], "board_defer": ["question"]}


def surface(machine: Mapping[str, Any], lane: str) -> LaneSurface:
    """An exit tool for each event an agent may fire from `lane`, in the structured machine record `machine`."""
    leaving: dict[str, str] = {}
    for route in machine["transitions"]:
        if lane in ([route["from"]] if isinstance(route["from"], str) else route["from"]):
            leaving.setdefault(route["event"], route["to"])
    exits: dict[str, ExitTool] = {}
    for writer in machine["writers"]:
        if writer["actor"] == "agent" and writer["event"] in leaving:
            name = _NAMES.get(writer["event"], f"board_{writer['event'].lower()}")
            exits.setdefault(name, ExitTool(name, writer["event"], leaving[writer["event"]], _schema(name)))
    return LaneSurface(exits=tuple(exits.values()))


def lanes_of(machine: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """Each lane's surface as the JSON `/api/machines` serves, by lane name."""
    return {state["id"]: asdict(surface(machine, state["id"])) for state in machine["states"]}


def _schema(name: str) -> dict[str, Any]:
    schema: dict[str, Any] = {
        "type": "object",
        "properties": _SCHEMAS.get(name, {}),
        "additionalProperties": False,
    }
    if name in _REQUIRED:
        schema["required"] = _REQUIRED[name]
    return schema
