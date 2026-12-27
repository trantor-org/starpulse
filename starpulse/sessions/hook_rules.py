"""What a harness's hook input says of its session, as `starpulse session-hook` and the hook route both read it."""

from collections.abc import Mapping
from typing import Any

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
