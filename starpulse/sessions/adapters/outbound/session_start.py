"""The session-start service the Kanban view's Start session reaches: `POST <url>/start/TASK-N`.

The service opens a session on the task's model and effort for the named harness and mode, and
answers `{"task", "url"}` once the session has its bridge, waiting up to a minute for it; a 502 or 504 says why
it could not. A Resume
of a task whose session another start is still booting answers `{"task", "deferred": true}`. Its address is the config's `session_start_url`.
"""

import json
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable

from starpulse.contracts.adapters import StartFailedError
from starpulse.contracts.harness import Harness

#: Seconds to wait for an answer: longer than the service's own minute for the bridge.
_TIMEOUT_S = 75.0


def starter(url: str | None, by: str | None = None) -> Callable[..., str] | None:
    """Start a task's session at the service `url` names and return the session's URL; None without an address.

    With `by`, each request names who starts the session (`?by=scheduler`), so the service can brief an unattended
    session differently from one an operator opened. Every start names `harness` and `mode` (default `interactive`)
    so the service can dispatch; an operator's start carries no `by` marker.
    """
    if url is None:
        return None
    base = url.rstrip("/")

    def start(
        task: str,
        *,
        harness: str = Harness.CLAUDE_CODE,
        mode: str = "interactive",
        verb: str = "Start",
        model: str | None = None,
        effort: str | None = None,
        text: str | None = None,
    ) -> str:
        params: dict[str, str] = {"harness": harness, "mode": mode}
        if by:
            params["by"] = by
        if verb != "Start":  # a verify session names its prompt verb and the model it runs on
            params["verb"] = verb
        params |= {name: value for name, value in (("model", model), ("effort", effort)) if value}
        if text:  # a Resume's first message: what the holder must do next
            params["text"] = text
        query = f"?{urllib.parse.urlencode(params)}"
        request = urllib.request.Request(f"{base}/start/{task}{query}", method="POST")
        try:
            with urllib.request.urlopen(request, timeout=_TIMEOUT_S) as response:
                answer = json.load(response)
                session = answer.get("url")
        except urllib.error.HTTPError as exc:
            # a 400 is the request the board built, a 5xx the service: neither is the task's
            board_fault = exc.code == 400 or exc.code >= 500
            raise StartFailedError(
                exc.read().decode(errors="replace").strip() or str(exc), board_fault=board_fault
            ) from exc
        except (OSError, ValueError) as exc:
            refused = isinstance(getattr(exc, "reason", exc), ConnectionRefusedError)  # nothing took the start
            raise StartFailedError(
                f"the session-start service at {base} did not answer: {exc}", unanswered=not refused
            ) from exc
        if not isinstance(session, str) or not session:
            if answer.get("deferred"):  # another start's session is booting: transient, so sent again, nothing parked
                raise StartFailedError(f"{task} was not started: its session is still starting")
            raise StartFailedError(f"the session-start service at {base} named no session for {task}")
        return session

    return start
