"""The session-start service the Kanban view's Start session reaches: `POST <url>/start/TASK-N`.

The service opens a session on the task's model and effort for the named harness and mode, and
answers `{"task", "url"}` once the session has its bridge, waiting up to a minute for it; a 502 or 504 says why
it could not. A start
still running near that timeout, or a Resume of a task whose session another start is still booting, answers
`{"task", "deferred": true}`. Its address is the config's `session_start_url`.
"""

import urllib.parse
from collections.abc import Callable

import httpx2

from starpulse.contracts.events.adapter_records import StartFailedError
from starpulse.contracts.sessions.harness import Harness

#: Seconds to wait for an answer: longer than the service's own minute for the bridge.
_TIMEOUT_S = 75.0


class DeferredSession(str):
    """The session URL of a start the service answered `deferred`: it reused the live pane as it was and typed nothing."""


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
        quiet: str | None = None,
        answer: str | None = None,
        reopen: str | None = None,
    ) -> str:
        params: dict[str, str] = {"harness": harness, "mode": mode}
        if quiet:  # a Resume that reopens the conversation and gives the session nothing to read
            params["quiet"] = quiet
        if by:
            params["by"] = by
        if verb != "Start":  # the service assumes `Start`
            params["verb"] = verb
        # `answer` resumes the conversation `reopen` with it as its user's own prompt
        named = (("model", model), ("effort", effort), ("answer", answer), ("reopen", reopen))
        params |= {name: value for name, value in named if value}
        if text:  # a Resume's first message: what the holder must do next
            params["text"] = text
        query = f"?{urllib.parse.urlencode(params)}"
        try:
            response = httpx2.request("POST", f"{base}/start/{task}{query}", timeout=_TIMEOUT_S, follow_redirects=True)
            if response.is_success:
                replied = response.json()
                session = replied.get("url")
        except (httpx2.HTTPError, ValueError) as exc:
            refused = isinstance(exc, httpx2.ConnectError)  # nothing took the start
            raise StartFailedError(
                f"the session-start service at {base} did not answer: {exc}", unanswered=not refused
            ) from exc
        if not response.is_success:
            # a 400 is the request the board built, a 5xx the service: neither is the task's
            board_fault = response.status_code == 400 or response.status_code >= 500
            raise StartFailedError(
                response.text.strip() or f"HTTP Error {response.status_code}: {response.reason_phrase}",
                board_fault=board_fault,
            )
        if not isinstance(session, str) or not session:
            if replied.get("deferred"):  # this or another start still runs: transient, so sent again, nothing parked
                raise StartFailedError(f"{task}'s session is still starting")
            raise StartFailedError(f"the session-start service at {base} named no session for {task}")
        return DeferredSession(session) if replied.get("deferred") else session

    return start
