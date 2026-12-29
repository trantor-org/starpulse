"""Search, task trails, machine authoring, subscriptions, incidents and session records: the board work no operation of
the served OpenAPI document does, as typed functions and as the tools the service's MCP endpoint serves in every lane.

A function raises `api_client.CliError`; its tool answers that as an error document.
"""

import argparse
import json
import re
import tomllib
import urllib.parse
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Annotated, Any

from pydantic import BaseModel, Field
from pydantic.json_schema import SkipJsonSchema
lazy import _starpulse_board
lazy import httpx2
lazy from pydantic_core import to_json
lazy from sqlalchemy import Engine

from starpulse.agent_tools.client import api_client
from starpulse.contracts.events.adapter_records import MAX_CITES
from starpulse.contracts.requests.tool_arguments import Text
lazy from starpulse.agent_tools.board import incident_tool, subscribe_tools
lazy from starpulse.agent_tools.serving.mcp_server import LocalTool
lazy from starpulse.board.adapters.native import task_keys
lazy from starpulse.event_log.database.location import database_url
lazy from starpulse.event_log.log.event_log import read_only_engine
lazy from starpulse.event_log.readmodel.machine_fold import TRAIL, TRAIL_SOURCED
lazy from starpulse.event_log.readmodel.read_model import ReadModel
lazy from starpulse.event_log.store import state_rows
lazy from starpulse.event_log.store.machine_registry import TASK_MACHINE
lazy from starpulse.harness.model.analytics import Analytics
lazy from starpulse.harness.model.claude_code_config import ClaudeCode
lazy from starpulse.machine_engine.adapters import mermaid_import
lazy from starpulse.machine_engine.adapters.machine_files import load_machine, read_document
lazy from starpulse.machine_engine.model.compiled import MachineDefinitionError
lazy from starpulse.runtime.config.file import SettingsMovedError, from_environment
lazy from starpulse.runtime.config.loading import Config, ConfigError, discover, load
lazy from starpulse.sessions.adapters.outbound.transcript_records import (
    records_by_task,
    session_records,
    session_records_through,
)
lazy from starpulse.sessions.ports.harness import Account
lazy from starpulse.sessions.ports.multiplexer import Multiplexer, MultiplexerError

__all__ = [
    "briefs",
    "import_mermaid",
    "machine_lanes",
    "machine_trail",
    "records_of_session",
    "search",
    "tools",
    "trace",
    "validate",
]

SEARCH_LIMIT = 100
#: The most tasks one `briefs` call takes.
_BRIEFS_LIMIT = 25
#: A brief's fields. Comments are not among them: with them a page does not fit one tool answer.
_BRIEF = ("key", "title", "state", "description", "criteria")
SEARCH_SECONDS = 15.0
_OWN_SESSION = "the session (default: this one)"
_RELATIVE = "; a relative path is read from the MCP server's directory"
_KEY = re.compile(r"^(?P<prefix>.*?)-(?P<number>\d+)$")


def _before(task: str, before: str) -> bool:
    """Whether `task` is of the prefix of the key `before` and was created ahead of it."""
    found, limit = _KEY.match(task), _KEY.match(before)
    return bool(found and limit and found["prefix"] == limit["prefix"] and int(found["number"]) < int(limit["number"]))


def search(
    url: str,
    words: str,
    *,
    limit: int = 10,
    days: int | None = None,
    labels: Sequence[str] = (),
    before: str | None = None,
) -> dict[str, Any]:
    """The tasks the search service at `url` ranks nearest `words` in meaning, best first, as `{task, title, lane, score,
    matches}`: `matches` is the field of the task's nearest piece, with the text around the words."""
    if not 0 < limit <= SEARCH_LIMIT or days is not None and days < 1 or before and not _KEY.match(before):
        raise api_client.CliError(
            "usage",
            f"search takes a limit from 1 to {SEARCH_LIMIT}, a positive finished-within-days and a task key as before",
        )
    if not words.strip():
        raise api_client.CliError("refused", "search needs at least one word to find")
    body = {"query": words, "limit": SEARCH_LIMIT if before else limit, "labels": list(labels)} | (
        {} if days is None else {"finished_within_days": days}
    )
    try:
        response = httpx2.request(
            "POST", f"{url.rstrip('/')}/tasks/search", json=body, timeout=SEARCH_SECONDS, follow_redirects=True
        )
    except httpx2.TimeoutException as slow:  # a search waits for the query vector: slow, not unreachable
        raise api_client.CliError("unavailable", f"slow search at {url}: timed out after {SEARCH_SECONDS:g}s") from slow
    except httpx2.HTTPError as down:
        raise api_client.CliError("unavailable", f"the task search at {url} is unreachable: {down}") from down
    if not response.is_success:
        try:
            said = response.json()["error"]
        except ValueError, KeyError, TypeError:
            said = f"HTTP Error {response.status_code}: {response.reason_phrase}"
        raise api_client.CliError("unavailable", f"the task search at {url} failed: {said}")
    found = response.json()["results"]
    hits = [hit for hit in found if not before or _before(hit["task"], before)]
    return {"query": words, "hits": hits[:limit]}


def briefs(base: str, ids: Sequence[str]) -> dict[str, Any]:
    """The key, title, state, description and criteria of the tasks keyed `ids`, archived ones too, in one call. Left
    out: a key that names no task."""
    keyed = " OR ".join(f"id={json.dumps(key, ensure_ascii=False)}" for key in ids)
    found = _every(base, "/api/v1/tasks", "tasks", {"view": "FULL", "filter": keyed})
    return {"tasks": [{name: task[name] for name in _BRIEF} for task in found]}


def _every(base: str, path: str, name: str, query: Mapping[str, object]) -> list[dict[str, Any]]:
    """The records under `name` of every page of the list `path` answers `query` with."""
    records: list[dict[str, Any]] = []
    token = ""
    while True:
        page = api_client.read_json(base, f"{path}?{urllib.parse.urlencode({**query, 'pageToken': token})}")
        records += page[name]
        if not (token := page["nextPageToken"]):
            return records


def _task_rows(base: str, task: str) -> list[dict[str, Any]]:
    try:
        return _every(base, f"/api/v1/tasks/{urllib.parse.quote(task, safe='')}/rows", "rows", {"pageSize": 250})
    except api_client.CliError as missing:
        if missing.code != "not_found":
            raise
        return []


def trace(base: str, task: str) -> dict[str, Any]:
    """The task's creation and Board lane changes, as the server's history has them."""
    found = api_client.get_task(base, task) or {}
    steps = next((row["trail"] for row in _task_rows(base, task) if row["machine"] == TASK_MACHINE), [])
    lanes = [None, *(step["state"] for step in steps)]
    path = [
        {"at": step["occurredOn"], "from": before, "to": step["state"], **({"by": step["by"]} if step["by"] else {})}
        for before, step in zip(lanes, steps, strict=False)
    ]
    if steps:
        made = {"at": steps[0]["occurredOn"], "event": "created", "from": None, "to": None, "by": steps[0]["by"]}
        path.insert(0, made)
    return {
        "task": task,
        "machine": None,
        "path": path,
        "steps": len(path),
        "plan_revisions": found.get("planRevisions", 0),
    }


def machine_trail(base: str, task: str, machine: str) -> dict[str, Any]:
    """The latest steps of the task's row on `machine`, as the server's history has them, and every step it took."""
    if machine.lower() == TASK_MACHINE.lower():
        raise api_client.CliError("usage", f"{machine} is the board: its lane changes are `board_trace`'s")
    row = next((row for row in _task_rows(base, task) if row["machine"] == machine), None)
    if row is None:
        api_client.read_json(
            base, f"/api/v1/machines/{urllib.parse.quote(machine, safe='')}"
        )  # a machine the server lacks is not_found
        return {"task": task, "machine": machine, "path": [], "steps": 0}
    # the rows read serves every logged step: keep as many as the machine's row stores, only a sourced one's steps named
    kept = TRAIL_SOURCED if any(step["id"] for step in row["trail"]) else TRAIL
    path = [{"at": step["occurredOn"], "event": step["event"], "state": step["state"]} for step in row["trail"][-kept:]]
    return {"task": task, "machine": machine, "path": path, "steps": row["steps"]}


def _checked(path: Path) -> dict[str, Any]:
    """One machine file's verdict: compiling it is what refuses a schema or a compile error."""
    try:
        load_machine(path)
    except MachineDefinitionError as error:
        errors = [{"file": str(error.file or path), "line": error.line, "message": str(error)}]
    except (AttributeError, TypeError) as error:  # a document that is no mapping, such as an empty file
        errors = [{"file": str(path), "line": None, "message": f"{path}: not a machine definition ({error})"}]
    else:
        errors = []
    return {"path": str(path), "ok": not errors, "errors": errors}


def _dead_migrations(path: Path, held: set[str]) -> list[dict[str, Any]]:
    """An error per `migrations` entry of `path` whose source State no live Task holds."""
    mapping = read_document(path).get("migrations", {})
    return [
        {
            "file": str(path),
            "line": None,
            "message": f"migrations entry {source} -> {target}: no live Task holds {source}",
        }
        for source, target in mapping.items()
        if source not in held
    ]


def _stranded(path: Path, engine: Engine) -> list[dict[str, Any]]:
    """The refusal activating `path` would make for the Board's Tasks as `engine`'s store holds them, by the same rules."""
    document = read_document(path)
    if document["name"] != TASK_MACHINE:
        return []
    with engine.connect() as db:
        try:
            _starpulse_board.check_stranded(db, to_json(state_rows.without_ids(document)).decode())
        except _starpulse_board.Refused as refusal:
            return [{"file": str(path), "line": None, "message": refusal.args[1]}]
    return []


def _loaded(config: Path | None) -> tuple[Path | None, Config]:
    """The config file `config` names, else the working directory's, and what it loads to."""
    path = config
    try:
        path = discover(config)
        return path, load(path)
    except (ConfigError, OSError, ValueError) as exc:
        raise api_client.CliError("refused", f"{path or 'config'}: {exc}") from exc


def machine_lanes(config: Path | None = None) -> dict[str, Any]:
    """The Board machine's lane names in machine order beside each retired name history still holds, from its file."""
    try:
        path = discover(config)
        machine = from_environment("board", "machine") or (
            tomllib.loads(path.read_text()).get("board", {}).get("machine") if path else None
        )
        if machine is None:
            raise api_client.CliError("usage", "the config declares no board.machine: there are no lanes to print")
        compiled = load_machine((path.resolve().parent if path else Path.cwd()) / str(machine))
    except (tomllib.TOMLDecodeError, MachineDefinitionError, SettingsMovedError, OSError) as exc:
        raise api_client.CliError("refused", str(exc)) from exc
    lanes = {state.id: compiled.labels[state.id] for state in compiled.machine.states if not state.initial}
    return {"lanes": list(lanes.values()), "aliases": {old: lanes[state] for old, state in compiled.aliases.items()}}


def validate(paths: Sequence[Path], config: Path | None = None) -> dict[str, Any]:
    """Every machine file checked; `ok` is false when any is refused.

    With `config`, checked against the Tasks of that config's event log, read only: a migrations entry no live Task
    holds is refused, and a Board that drops a State a live Task holds with no entry for it.
    """
    machines = [_checked(path) for path in paths]
    if config is not None:
        path, loaded = _loaded(config)
        url = database_url(loaded.database_url, path.parent if path else Path.cwd())
        engine = read_only_engine(url)
        if not Path(str(engine.url.database).removeprefix("file:")).is_file():
            raise api_client.CliError("refused", f"no store to check against at {url}")
        # finished Tasks too: an activation moves their State as it does an open one's
        held = {key or state for _, state, key in ReadModel(engine).held_tasks(finished=True)}
        for machine in machines:
            if machine["ok"]:
                file = Path(machine["path"])
                machine["errors"] = [*_dead_migrations(file, held), *_stranded(file, engine)]
                machine["ok"] = not machine["errors"]
        engine.dispose()
    return {"ok": all(machine["ok"] for machine in machines), "machines": machines}


def import_mermaid(source: Path, out: Path | None = None) -> dict[str, Any]:
    """Write the draft machine of the diagram in `source`; an existing file is never overwritten."""
    if not source.is_file():
        raise api_client.CliError("not_found", f"{source} is not a file")
    try:
        return {"written": str(mermaid_import.import_file(source, out))}
    except (MachineDefinitionError, OSError) as exc:
        raise api_client.CliError("refused", f"{source}: {exc}") from exc


def records_of_session(
    session: str,
    transcripts: Path | None = None,
    config: Path | None = None,
    *,
    machine_of: Callable[[str], tuple[Account, Multiplexer] | None] = lambda session: None,
) -> dict[str, Any]:
    """One session's transcript records grouped by the task each belongs to, in the order the tasks are first named.

    They are read from the files under `transcripts`; else on the machine `machine_of` names for the session, through
    its account's adapter; else under `[board] transcripts`, else in Claude Code's own directory."""
    path, loaded = _loaded(config)
    if transcripts is None and (machine := machine_of(session)):
        account, route = machine
        try:
            records = session_records_through(route, account.env, session)
        except MultiplexerError as error:
            raise api_client.CliError("unavailable", str(error)) from error
        where = f"on account {account.name}"
    else:
        root = loaded.session_harness(str(transcripts) if transcripts else None).transcripts
        records, where = session_records(root, session), f"under {root}"
    if records is None:
        raise api_client.CliError("not_found", f"no transcript of session {session} {where}")
    keys = (loaded.claude_code or ClaudeCode()).keys(task_keys(loaded.board, path.parent if path else Path.cwd()))
    groups = records_by_task(records, keys, loaded.analytics or Analytics())
    return {
        "session": session,
        "records": len(records),
        "groups": [{"task": task, "records": found} for task, found in groups.items()],
    }


class _Search(BaseModel):
    query: Text
    limit: Annotated[int, Field(ge=1, le=SEARCH_LIMIT)] | SkipJsonSchema[None] = Field(None, description="default 10")
    finished_within_days: Annotated[int, Field(ge=1)] | SkipJsonSchema[None] = None
    labels: list[Text] | SkipJsonSchema[None] = Field(None, description="keep tasks carrying every one")
    before: Text | SkipJsonSchema[None] = Field(None, description="keep tasks of this key's prefix created ahead of it")


class _Briefs(BaseModel):
    ids: list[Text] = Field(min_length=1, max_length=_BRIEFS_LIMIT, description="the tasks' keys (`PROJ-45`)")


class _Trace(BaseModel):
    task: Text = Field(description="the task's key (`PROJ-45`)")


class _MachineTrail(_Trace):
    machine: Text = Field(description="the machine's name (`in-progress`)")


class _Subscription(BaseModel):
    subjects: list[Text] = Field(min_length=1)
    session: Text | SkipJsonSchema[None] = Field(None, description=_OWN_SESSION)


class _Incident(BaseModel):
    type: Text = Field(description="the topic: the shared thing that is broken (`ci`, `preview`, `global`)")
    key: Text = Field(description="which one")
    failure: Text = Field(
        description="what failed: the operation and its error line, which the owner task states to the session that takes it"
    )
    owner: Text | SkipJsonSchema[None] = Field(
        None, description="an open task that owns the fault, instead of a filed one"
    )
    failing_pull: bool | SkipJsonSchema[None] = Field(
        None, description="park your task only while its pull request checks fail"
    )
    cites: Annotated[list[Text], Field(max_length=MAX_CITES)] | SkipJsonSchema[None] = Field(
        None,
        description="refs of the failure observed, linked to the owner task "
        "(`pipeline:woodpecker:<owner/repo>:<n>`, `test:pytest:<owner/repo>:<module path>`)",
    )
    session: Text | SkipJsonSchema[None] = Field(None, description=_OWN_SESSION)


class _SessionRecords(BaseModel):
    session: Text = Field(description="the Claude Code session id")
    transcripts: Text | SkipJsonSchema[None] = Field(
        None, description=f"the directory of `<project>/<session>.jsonl` files{_RELATIVE}"
    )


class _Validate(BaseModel):
    paths: list[Text] = Field(min_length=1, description=f"the machine files{_RELATIVE}")
    config: Text | SkipJsonSchema[None] = Field(
        None,
        description=f"also check against its event log's live tasks: a dead migrations entry, a dropped held State{_RELATIVE}",
    )


class _ImportMermaid(BaseModel):
    source: Text = Field(description=f"the `.mmd` file{_RELATIVE}")
    out: Text | SkipJsonSchema[None] = Field(
        None, description=f"default: .starpulse/machines/<source name>.yaml{_RELATIVE}"
    )


def _tool(
    description: str,
    model: type[BaseModel],
    call: Callable[[dict[str, Any]], dict[str, Any]],
    *,
    read_only: bool = False,
) -> LocalTool:
    def answered(arguments: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        try:
            document = call(arguments)
        except api_client.CliError as exc:
            return {"error": str(exc), "code": exc.code, **exc.extra}, True
        return document, document.get("ok") is False

    return LocalTool(description, model, answered, read_only=read_only)


def tools(
    base: str,
    environ: Mapping[str, str],
    search_url: str | None = None,
    *,
    machine_of: Callable[[str], tuple[Account, Multiplexer] | None] = lambda session: None,
) -> dict[str, LocalTool]:
    """The tools of this module's functions, against the server at `base`; a relative path is read from the MCP
    server's directory, and the config is that directory's `.starpulse/starpulse.toml`. `board_search` asks the task search at
    `search_url`; with none it is left out. `machine_of` is `records_of_session`'s."""

    def path(value: str | None) -> Path | None:
        return Path(value) if value else None

    def subscription(handler: str) -> Callable[[dict[str, Any]], dict[str, Any]]:
        return lambda a: getattr(subscribe_tools, handler)(
            argparse.Namespace(subject=a["subjects"], session=a.get("session"), config=None), environ
        )

    def incident(a: dict[str, Any]) -> dict[str, Any]:
        named = argparse.Namespace(
            type=a["type"],
            key=a["key"],
            failure=a.get("failure"),
            owner=a.get("owner"),
            failing_pull=a.get("failing_pull", False),
            cites=a.get("cites"),
            server=base,
            config=None,
            session=a.get("session"),
            harness=None,
        )
        return incident_tool.open_incident(named, environ)

    named = {
        "board_briefs": _tool(
            "The key, title, state, description and criteria of up to 25 tasks in one call, an archived task's too, "
            "with no comments (`board_task` reads a task's). Left out: a key that names no task.\n"
            "HTTP: GET /api/v1/tasks",
            _Briefs,
            lambda a: briefs(base, a["ids"]),
            read_only=True,
        ),
        "board_trace": _tool(
            "A task's creation and Board lane changes, with its count of plan revisions.",
            _Trace,
            lambda a: trace(base, a["task"]),
        ),
        "board_machine_trail": _tool(
            "A task's latest steps on one machine other than the board, in order, with its count of every step.",
            _MachineTrail,
            lambda a: machine_trail(base, a["task"], a["machine"]),
        ),
        "board_subscribe": _tool(
            "Add subjects of the board's stream to a session's NATS consumer, kept until `board_unsubscribe`.",
            _Subscription,
            subscription("subscribe"),
        ),
        "board_unsubscribe": _tool(
            "Remove subjects from a session's NATS consumer.",
            _Subscription,
            subscription("unsubscribe"),
        ),
        "board_incident": _tool(
            "Post `incident.<type>.<key>` to its topic, a fault several sessions share: the task actor files its owner "
            "task, or joins the one it has, and parks your task on it; each session subscribed to the topic judges its "
            "own hold.",
            _Incident,
            incident,
        ),
        "board_session_records": _tool(
            "A Claude Code session's transcript records, grouped by the task each belongs to.",
            _SessionRecords,
            lambda a: records_of_session(a["session"], path(a.get("transcripts")), machine_of=machine_of),
        ),
        "machine_validate": _tool(
            "Check machine files; `ok` false names each refusal with its file and line.",
            _Validate,
            lambda a: validate([Path(each) for each in a["paths"]], path(a.get("config"))),
        ),
        "machine_import_mermaid": _tool(
            "Write a draft machine from a `stateDiagram-v2` file; an existing file is never overwritten.",
            _ImportMermaid,
            lambda a: import_mermaid(Path(a["source"]), path(a.get("out"))),
        ),
    }
    if search_url:
        named["board_search"] = _tool(
            "The tasks the task search ranks nearest the words in meaning, best first, each with the text of its nearest piece.",
            _Search,
            lambda a: search(
                search_url,
                a["query"],
                limit=a.get("limit", 10),
                days=a.get("finished_within_days"),
                labels=a.get("labels", ()),
                before=a.get("before"),
            ),
        )
    return named
