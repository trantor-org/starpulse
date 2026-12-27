"""What a harness's hook input says of its session, as `starpulse session-hook` and the hook route both read it, and
the headers a session's hooks and tool calls name themselves with."""

from collections.abc import Mapping
from typing import Any

#: The header naming the id a launch gave its session; empty in a session a person opened.
SESSION_HEADER = "X-Starpulse-Session"
#: The tool server's request headers and the launch variables that fill them.
TOOL_HEADERS = {
    "X-Starpulse-Task": "STARPULSE_TASK",
    "X-Starpulse-Worktree": "STARPULSE_WORKTREE",
    SESSION_HEADER: "STARPULSE_LAUNCH",
}


def claude_code_tool_server(url: str) -> dict[str, Any]:
    """Claude Code's entry for the tool server at `url`, its headers filled from the launch variables."""
    headers = {name: f"${{{variable}:-}}" for name, variable in TOOL_HEADERS.items()}
    return {"type": "http", "url": url, "headers": headers}


#: Each harness's event before a tool call, and the field of its input that names the session.
BEFORE_TOOL = {"PreToolUse": ("session_id", "claude-code"), "preToolUse": ("conversation_id", "cursor")}


def take_answer(payload: Mapping[str, Any]) -> dict[str, Any] | None:
    """What a hook before a tool call answers: a `board_take` call's input with the calling session in it, else nothing.
    The payload's event is one of `BEFORE_TOOL`."""
    event = str(payload.get("hook_event_name"))
    field, harness = BEFORE_TOOL[event]
    session, asked = payload.get(field), payload.get("tool_input")
    if not session or not isinstance(asked, dict):
        return None
    if not str(payload.get("tool_name")).endswith(("__board_take", ":board_take")):
        return None
    updated = {**asked, "session": session, "harness": harness}
    if event == "preToolUse":
        return {"permission": "allow", "updated_input": updated}  # Cursor's answer must name a permission
    return {"hookSpecificOutput": {"hookEventName": event, "updatedInput": updated}}


def turn_end(payload: Mapping[str, Any]) -> str:
    """What a `Stop` reports: `active` while a job the session started still runs, else `settled`."""
    jobs = payload.get("background_tasks") or ()
    return "active" if any(isinstance(job, dict) and job.get("status") == "running" for job in jobs) else "settled"
