"""The models Claude Code reports to a program that drives it.

Its command line lists none, but the answer to the `initialize` control request of its stream-json input, which the Agent
SDK reads its supported models from, does. No prompt is sent, so asking costs no model call. Its `default` is a choice of
model and is left out.
"""

import json
import shlex
import subprocess

from starpulse.sessions.ports.harness import DetectedModel, ModelsUnreadError, why_unlisted

_ASK = json.dumps({"type": "control_request", "request_id": "models", "request": {"subtype": "initialize"}})
#: A shell line, since an account's adapter runs a command and gives it no input. Hooks are off: no session starts.
COMMAND = (
    "sh",
    "-c",
    f"printf '%s\\n' {shlex.quote(_ASK)} | claude -p --input-format stream-json --output-format stream-json --verbose "
    "--no-session-persistence --strict-mcp-config --setting-sources user "
    f"--settings {shlex.quote(json.dumps({'disableAllHooks': True}))}",
)


def _answered(done: subprocess.CompletedProcess[str]) -> list[dict[str, str]]:
    for line in done.stdout.splitlines():
        try:
            said = json.loads(line)
            if said["type"] == "control_response":
                return said["response"]["response"]["models"]
        except ValueError, KeyError, TypeError:
            continue
    raise ModelsUnreadError(f"claude reported no model: {why_unlisted(done)}")


def listed(done: subprocess.CompletedProcess[str]) -> tuple[DetectedModel, ...]:
    """Each model the run `done` reports, once, in its order."""
    found: dict[str, DetectedModel] = {}
    for each in _answered(done):
        if each["value"] != "default":
            found.setdefault(
                each.get("resolvedModel") or each["value"], DetectedModel(each["displayName"], each["value"])
            )
    return tuple(found.values())
