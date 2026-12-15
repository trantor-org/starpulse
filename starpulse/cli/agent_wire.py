"""How an agent verb reaches a server: its address and token, the JSON reads and writes, and the error a verb raises."""

import functools
import http.client
import json
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from starpulse.contracts.stamps import epochs
from starpulse.sessions.ports.harness import SessionHarness
lazy from starpulse.runtime.config import ConfigError, discover, load

#: serve's default `--port`, where a server runs unless the caller says otherwise.
DEFAULT_SERVER = "http://localhost:8766"
#: A read the server refuses with a 503 and `Retry-After` is sent again after that wait, at most this many sends in all,
#: each wait capped at `BUSY_PAUSE_MAX_S` seconds: a refusal is a saturated pool, over within moments.
BUSY_SENDS = 4
BUSY_PAUSE_MAX_S = 8
#: A create the server did not answer is sent again under its `request_key`, at most this many sends in all, pausing
#: the server's `retry_after` (`KEYED_PAUSE_S` seconds when it names none, at most `BUSY_PAUSE_MAX_S`) between: the server answers a repeated key with
#: the first send's answer and files nothing.
KEYED_SENDS = 4
KEYED_PAUSE_S = 2


class CliError(Exception):
    """A request a verb cannot answer: `code` is one of `_ERROR_EXIT`, the message says why."""

    def __init__(self, code: str, message: str, **extra: Any) -> None:
        super().__init__(message)
        self.code = code
        self.extra = extra
        """Keys the error document carries beside `error` and `code`."""


def session_harness(config: Path | None = None, transcripts: str | None = None) -> SessionHarness:
    """The harness adapter the config names, the default one's when there is no config; refused when the config is unreadable."""
    try:
        return load(discover(config), adapters=False).session_harness(transcripts)
    except (ConfigError, OSError, ValueError) as exc:
        raise CliError("refused", f"config: {exc}") from exc


class Server(str):
    """A server's address, which formats as the address, carrying the bearer token every request to it sends."""

    token: str
    defaulted: bool
    """True when neither `--server` nor `STARPULSE_URL` named it."""

    def __new__(cls, address: str, token: str = "", defaulted: bool = False) -> Server:
        server = super().__new__(cls, address)
        server.token = token
        server.defaulted = defaulted
        return server

    def refusal(self, status: int, reply: object) -> CliError | None:
        """The error for the default server's 400 with no JSON reply, which is a TLS server refusing plain http when the
        caller never said where the server is; None for any other reply, which keeps its own reason."""
        if status != 400 or not self.defaulted or reply:
            return None
        return CliError(
            "unavailable",
            f"{self} answered 400, a TLS server refusing plain http: STARPULSE_URL is unset, "
            "so set it (export STARPULSE_URL=https://host:port) or pass --server",
        )


def server_url(flag: str | None, environ: Mapping[str, str]) -> Server:
    """The server to read: the `--server` flag, else `STARPULSE_URL`, else the default, without a trailing slash, with
    `STARPULSE_TOKEN` as its bearer token."""
    named = flag or environ.get("STARPULSE_URL")
    return Server((named or DEFAULT_SERVER).rstrip("/"), environ.get("STARPULSE_TOKEN", ""), defaulted=not named)


@functools.cache
def _checkout_commit() -> str:
    """The commit of the checkout this client runs from, read from its `.git`, "" outside one."""
    here = Path(__file__).resolve()
    if (dot := next((d / ".git" for d in here.parents if (d / ".git").exists()), None)) is None:
        return ""
    try:
        git = Path(dot.read_text().partition("gitdir:")[2].strip()) if dot.is_file() else dot
        head = (git / "HEAD").read_text().strip()
        if not head.startswith("ref: "):
            return head
        ref = head.removeprefix("ref: ")
        common = git / (git / "commondir").read_text().strip() if (git / "commondir").exists() else git
        if (loose := common / ref).exists():
            return loose.read_text().strip()
        packed = (common / "packed-refs").read_text().splitlines()
        return next((line.split()[0] for line in packed if line.endswith(f" {ref}")), "")
    except OSError:
        return ""


def auth(base: str) -> dict[str, str]:
    """The headers every request to `base` carries: the `cli` client name, which the server's latency metric labels as
    its caller, the commit it runs from, by which a server that refuses a field it does not take names the client
    stale (a server that knows no such header ignores it), and the Authorization bearer token, if any."""
    named = {"X-StarPulse-Client": "cli", **({"X-StarPulse-Client-Commit": c} if (c := _checkout_commit()) else {})}
    return {**named, "Authorization": f"Bearer {base.token}"} if isinstance(base, Server) and base.token else named


def _open_get(request: urllib.request.Request, timeout: float) -> Any:
    """The response to a GET, sent once more when the server closed the connection before any byte (an empty reply, as
    a restart does to a request it had taken); a second empty reply, and any other failure, raises."""
    try:
        return urllib.request.urlopen(request, timeout=timeout)
    except ConnectionResetError:  # `RemoteDisconnected` is one; a refused connection is not
        return urllib.request.urlopen(request, timeout=timeout)


def get(base: str, path: str, timeout: float = 10.0) -> tuple[int, Any]:
    """The status and JSON body the server at `base` answers `path` with; None for a body that is no JSON. `timeout`
    is the seconds the server may take to answer; an empty reply is sent once more, and a 503 that carries
    `Retry-After` is waited out and sent again, up to `BUSY_SENDS` sends."""
    for send in range(1, BUSY_SENDS + 1):
        status, document, wait = _get_once(base, path, timeout)
        if status != 503 or not wait.isdigit() or send == BUSY_SENDS:
            return status, document
        # adr-exempt: retry
        time.sleep(min(int(wait), BUSY_PAUSE_MAX_S))
    raise AssertionError("unreachable")


def _get_once(base: str, path: str, timeout: float) -> tuple[int, Any, str]:
    """One read's status, JSON body and `Retry-After` header (empty when absent)."""
    try:
        with _open_get(urllib.request.Request(f"{base}{path}", headers=auth(base)), timeout) as resp:
            return resp.status, epochs(json.load(resp)), ""
    except urllib.error.HTTPError as exc:
        wait = exc.headers.get("Retry-After", "") if exc.headers else ""
        try:
            body = json.load(exc)
        except ValueError:
            body = None
        if isinstance(base, Server) and (refusal := base.refusal(exc.code, body)):
            raise refusal from exc
        return exc.code, body, wait
    except (OSError, ValueError) as exc:
        raise CliError("unavailable", f"cannot reach StarPulse at {base}: {exc}") from exc


def get_checked(base: str) -> dict[str, Any]:
    """What `doctor` checks of a server: that it counts its tasks, and what its runs adapter lists and reports."""
    status, counted = get(base, "/api/tasks?limit=0")
    if status != 200 or not isinstance(counted, dict) or "total" not in counted:
        raise CliError("unavailable", f"{base} answered {status} for /api/tasks: is it a StarPulse server?")
    runs = get_runs(base)
    return {
        "flows": [{"name": "board", "open": counted["total"]}],
        "dags": runs["items"],
        "error": runs["error"],
        "cues": runs.get("cues", []),
    }


def read_json(base: str, path: str) -> Any:
    """The JSON body `path` answers a GET with; a 404 is `not_found`, any other refusal `unavailable`."""
    status, document = get(base, path)
    if status == 404:
        raise CliError("not_found", f"{base} holds nothing at {path}")
    if status != 200:
        raise CliError("unavailable", f"{base} answered {status} for {path}: is it a StarPulse server?")
    return document


def get_task(base: str, task: str) -> dict[str, Any] | None:
    """The Detail of `task` (`GET /api/tasks/{id}`), or None when the board holds none."""
    try:
        return read_json(base, f"/api/tasks/{urllib.parse.quote(task, safe='')}")
    except CliError as missing:
        if missing.code == "not_found":
            return None
        raise


#: One machine and the id and state of each task it holds: the board machine's are the tasks, every other's its own rows.
_MACHINE = (
    "name source states { id name initial final role priority } transitions { source target event cite { skill quote } } "
    "submachines { state machine exits parent when routes skill } launches writers next { kind name } dagActors mainLine tiers"
)
_BOARD_HELD = "tasks { items { id state } }"
_MACHINE_HELD = "tasks(filter: {ids: []}) { machineTasks(only: $name) { id state } }"


def get_machine(base: str, name: str) -> dict[str, Any] | None:
    """The flow of the machine `name` with each of its tasks as id and state, or None when the server draws no such
    machine. Kept only for `trantor_lib.starpulse_client.machine_view`, which still reads over GraphQL; no CLI read uses it."""
    held = _BOARD_HELD if name == "board" else _MACHINE_HELD
    query = f"query Machine($name: String!) {{ board {{ machines(only: $name) {{ {_MACHINE} }} }} {held} }}"
    data = graphql(base, query, {"name": name}, whole=True)
    if not (machines := data["board"]["machines"]):
        return None
    found, tasks = machines[0], data["tasks"]
    rows = (
        tasks.get("items", [])
        if found["name"] == "board"
        else [{key: value for key, value in row.items() if key != "machine"} for row in tasks.get("machineTasks", [])]
    )
    return {"name": found["name"], "machine": _present(found), "agents": rows}


def _present(value: Any) -> Any:
    """A GraphQL object without its null fields, as the machine documents the verbs read hold it."""
    if isinstance(value, dict):
        return {key: _present(item) for key, item in value.items() if item is not None}
    if isinstance(value, list):
        return [_present(item) for item in value]
    return value


def get_pages(base: str, path: str, query: dict[str, str]) -> tuple[int, Any]:
    """Every item of the list `path` answers a GET of `query` with, read one default-size page per request, so no single
    read grows with the list; the first refusal as answered."""
    items: list[Any] = []
    while True:
        status, document = get(base, f"{path}?{urllib.parse.urlencode({**query, 'offset': len(items)})}")
        if status != 200 or not isinstance(document, dict) or "items" not in document:
            return status, document
        items += document["items"]
        if not document["items"] or len(items) >= document.get("total", 0):
            return status, {**document, "items": items}


def get_runs(base: str) -> dict[str, Any]:
    """The jobs the server at `base` answers: every runs workflow with its latest run, and what the adapter reported."""
    status, document = get(base, "/api/jobs")
    if status == 200 and isinstance(document, dict) and document.get("total", 0) > len(document.get("items", [])):
        status, document = get(base, f"/api/jobs?limit={document['total']}")  # every job on one page
    if status != 200 or not isinstance(document, dict) or not document.keys() >= {"items", "error"}:
        raise CliError("unavailable", f"{base} answered {status} for /api/jobs: is it a StarPulse server?")
    return document


# Kept only for callers outside the CLI that still read over GraphQL; no CLI read or tool uses it.
def graphql(
    base: str,
    query: str,
    variables: dict[str, Any],
    *,
    whole: bool = False,
    timeout: float | None = None,
    link: Link | None = None,
) -> dict[str, Any]:
    """The `data` of `query` run at `/graphql`; a refusal, a GraphQL error that leaves no `data` (any error when
    `whole`) or a 503 still busy after `BUSY_SENDS` sends is a `CliError`, which names a server older than this CLI when
    it does not know a field the query asks for. `timeout` is the seconds it waits for each answer; `link` carries each send, else each opens its own connection."""
    waiting: dict[str, Any] = {} if timeout is None else {"timeout": timeout}  # else `post`'s own
    if link is not None:
        waiting["link"] = link
    for send in range(1, BUSY_SENDS + 1):
        try:
            status, reply = post(base, "/graphql", {"query": query, "variables": variables}, **waiting)
            break
        except CliError as busy:
            if "retry_after" not in busy.extra or send == BUSY_SENDS:
                raise
            # adr-exempt: retry
            time.sleep(min(busy.extra["retry_after"], BUSY_PAUSE_MAX_S))
    else:
        raise AssertionError("unreachable")
    raised = reply.get("errors") or []
    errors = [str(error.get("message")) for error in raised]
    if status != 200 or not isinstance(reply.get("data"), dict) or (whole and errors):
        older = any((error.get("extensions") or {}).get("code") == "GRAPHQL_VALIDATION_FAILED" for error in raised)
        hint = " (the server is older than this CLI: update it)" if older else ""
        raise CliError("unavailable", f"{base} /graphql: {'; '.join(errors) or f'answered {status}'}{hint}")
    return reply["data"]


def post(
    base: str, path: str, body: dict[str, Any], timeout: float = 10.0, *, link: Link | None = None
) -> tuple[int, dict[str, Any]]:
    if link is None:
        return _send("POST", base, path, body, timeout)
    return _send("POST", base, path, body, timeout, link=link)


def put(base: str, path: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    return _send("PUT", base, path, body)


def patch(base: str, path: str, body: dict[str, Any], timeout: float = 10.0) -> tuple[int, dict[str, Any]]:
    return _send("PATCH", base, path, body, timeout)


def delete(base: str, path: str, body: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
    return _send("DELETE", base, path, body)


class Link:
    """One connection to a server, kept open across the requests sent over it inside its `with`: a walk of pages pays the
    TLS handshake once, not per page, which is a fifth of a cold archive page's time."""

    def __init__(self, base: str) -> None:
        self._base = urllib.parse.urlsplit(base)
        self._connection: http.client.HTTPConnection | None = None

    def __enter__(self) -> Link:
        return self

    def __exit__(self, *_: object) -> None:
        if self._connection is not None:
            self._connection.close()

    def exchange(
        self, method: str, path: str, data: bytes | None, headers: Mapping[str, str], timeout: float
    ) -> tuple[int, http.client.HTTPMessage, dict[str, Any]]:
        """The status, headers and JSON object of the answer; a connection the server closed since the last request is
        opened again once, which resends the request: carry reads only."""
        for fresh in (self._connection is None, True):
            if self._connection is None:
                kind = http.client.HTTPSConnection if self._base.scheme == "https" else http.client.HTTPConnection
                self._connection = kind(self._base.netloc, timeout=timeout)
            self._connection.timeout = timeout
            if self._connection.sock is not None:
                self._connection.sock.settimeout(timeout)
            try:
                self._connection.request(method, f"{self._base.path}{path}", data, dict(headers))
                answer = self._connection.getresponse()
                return answer.status, answer.msg, _json_or_empty(answer)
            except http.client.RemoteDisconnected, ConnectionResetError, BrokenPipeError:
                self._connection.close()
                self._connection = None
                if fresh:
                    raise
        raise AssertionError("unreachable")


def _send(
    method: str, base: str, path: str, body: dict[str, Any] | None, timeout: float = 10.0, *, link: Link | None = None
) -> tuple[int, dict[str, Any]]:
    """The status and JSON object the server at `base` answers `method` of `body` to `path` with; {} for any other body.
    A `link` carries the request, else it opens its own connection.

    A 503 that carries `Retry-After` is the server asking the caller to send the write again, and raises `CliError`
    `unavailable` whose document names `retry_after`, the seconds to wait.
    """
    data = None if body is None else json.dumps(body).encode()
    headers = {"Content-Type": "application/json", **auth(base)}
    try:
        if link is not None:
            code, answered, reply = link.exchange(method, path, data, headers, timeout)
            if code >= 400 and (refusal := _refusal(base, code, reply, answered)):
                raise refusal
            return code, reply
        request = urllib.request.Request(f"{base}{path}", data=data, headers=headers, method=method)
        with urllib.request.urlopen(
            request,
            timeout=timeout,  # seconds the board writer or the runs adapter may take to answer
        ) as resp:
            return resp.status, _json_or_empty(resp)
    except urllib.error.HTTPError as exc:  # before OSError, which it subclasses
        reply = _json_or_empty(exc)
        if refusal := _refusal(base, exc.code, reply, exc.headers):
            raise refusal from exc
        return exc.code, reply
    except (OSError, ValueError) as exc:
        named = _migrating(base) if isinstance(exc, TimeoutError) and method != "GET" else ""
        raise CliError("unavailable", f"cannot reach StarPulse at {base}: {exc}{named}") from exc


def _refusal(base: str, code: int, reply: dict[str, Any], headers: Any) -> CliError | None:
    if isinstance(base, Server) and (refusal := base.refusal(code, reply)):
        return refusal
    wait = headers.get("Retry-After", "")
    if code == 503 and wait.isdigit():
        return CliError("unavailable", str(reply.get("error") or f"{base} answered 503"), retry_after=int(wait))
    return None


def _migrating(base: str) -> str:
    try:
        _, health = _send("GET", base, "/api/health", None, timeout=2.0)
    except CliError:
        return ""
    named = health.get("migration")
    return f" ({named})" if named else ""


def put_keyed(
    base: str,
    path: str,
    body: dict[str, Any],
    key: str | None = None,
    send_once: Callable[[str, str, dict[str, Any]], tuple[int, dict[str, Any]]] | None = None,
) -> tuple[int, dict[str, Any]]:
    """`send_once` (`put` by default, `patch` for a task edit, `delete` for a task archive, `post` for a create or a batch) of `body` under `key`, else a fresh `request_key`, sent
    again with it while the server is unavailable.

    A send that timed out may have applied, so only a repeat under its key is safe: the server answers it with the
    first send's answer. The last send's `CliError` is raised after `KEYED_SENDS` sends. It carries `outcome: unknown`
    when any send failed without showing the write never arrived (a busy refusal and a refused connection do), because
    that send's write may have landed.
    """
    keyed = {**body, "request_key": key or uuid.uuid4().hex}
    landed_maybe = False
    for send in range(1, KEYED_SENDS + 1):
        try:
            return (send_once or put)(base, path, keyed)
        except CliError as unavailable:
            if unavailable.code != "unavailable":
                raise
            cause = unavailable.__cause__
            refused = isinstance(getattr(cause, "reason", cause), ConnectionRefusedError)
            landed_maybe |= "retry_after" not in unavailable.extra and not refused
            if send == KEYED_SENDS:
                if landed_maybe:
                    unavailable.extra["outcome"] = "unknown"
                    unavailable.args = (
                        f"{unavailable}; the write may have landed, so read what it wrote before sending it again",
                    )
                raise
            pause = min(unavailable.extra.get("retry_after", KEYED_PAUSE_S), BUSY_PAUSE_MAX_S)
        # adr-exempt: retry
        time.sleep(pause)
    raise AssertionError("unreachable")


def _json_or_empty(resp: Any) -> dict[str, Any]:
    try:
        document = json.load(resp)
    except ValueError:
        return {}
    return epochs(document) if isinstance(document, dict) else {}
