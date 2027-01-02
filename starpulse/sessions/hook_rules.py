"""What a harness's hook input says of its session, as the hook route reads it, the hook and the headers a session's
hooks and tool calls name themselves with, and the command that opens a session."""

import json
import shlex
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from starpulse.contracts.requests import agent_key
from starpulse.contracts.requests.writer import writer_name
from starpulse.contracts.sessions.harness import Harness
from starpulse.contracts.values.store_values import SessionReport
from starpulse.contracts.values.task_values import EffortLevel

#: The header naming the id a launch gave its session; empty in a session a person opened.
SESSION_HEADER = "X-Starpulse-Session"
#: The headers a hook posting a session's inbox carries: its socket, and the token the socket takes.
INBOX_HEADER = "X-Starpulse-Inbox"
INBOX_TOKEN_HEADER = "X-Starpulse-Inbox-Token"
#: The header such a hook names its session's `CLAUDE_CODE_ENTRYPOINT` with, which tells a Remote Control session.
ENTRYPOINT_HEADER = "X-Starpulse-Entrypoint"
#: The header naming the Claude Code settings folder a session runs under, which tells its account; empty for the
#: default folder, so a session that sends none has not said.
CONFIG_DIR_HEADER = "X-Starpulse-Config-Dir"
#: The variable that names a Claude Code session's settings folder.
CONFIG_DIR_VARIABLE = "CLAUDE_CONFIG_DIR"
#: The request header naming the folder a session works in.
WORKTREE_HEADER = "X-Starpulse-Worktree"
#: The tool server's request headers and the session's variables that fill them.
TOOL_HEADERS = {
    "X-Starpulse-Task": "STARPULSE_TASK",
    WORKTREE_HEADER: "STARPULSE_WORKTREE",
    SESSION_HEADER: "STARPULSE_LAUNCH",
    CONFIG_DIR_HEADER: CONFIG_DIR_VARIABLE,
    agent_key.HEADER: agent_key.VARIABLE,
}


def claude_code_tool_server(url: str) -> dict[str, Any]:
    """Claude Code's entry for the tool server at `url`, its headers filled from the launch variables."""
    headers = {name: f"${{{variable}:-}}" for name, variable in TOOL_HEADERS.items()}
    return {"type": "http", "url": url, "headers": headers}


def claude_code_hook(server: str) -> dict[str, Any]:
    """Claude Code's HTTP hook posting each input to the StarPulse at `server`, naming the id a launch gave and
    sending its key."""
    launched = TOOL_HEADERS[SESSION_HEADER]
    return {
        "type": "http",
        "url": f"{server}/api/v1/sessions:hook?harness=claude-code",
        "headers": {SESSION_HEADER: f"${launched}", agent_key.HEADER: f"${agent_key.VARIABLE}"},
        "allowedEnvVars": [launched, agent_key.VARIABLE],
        "timeout": 45,
    }


def inbox_headers(environ: Mapping[str, str]) -> dict[str, str]:
    """The headers `claude_code_inbox_hook` sends from `environ`; none for a session with no inbox."""
    socket, token = environ.get("CLAUDE_CODE_MESSAGING_SOCKET"), environ.get("CLAUDE_CODE_MESSAGING_TOKEN")
    if not socket or not token:
        return {}
    opened = environ.get("CLAUDE_CODE_ENTRYPOINT", "")
    return {INBOX_HEADER: socket, INBOX_TOKEN_HEADER: token, ENTRYPOINT_HEADER: opened}


def claude_code_inbox_hook(server: str) -> dict[str, Any]:
    """Claude Code's command hook posting its input, with the session's inbox socket and token and how it was opened, to
    the StarPulse at `server`. `curl` reads the input on stdin and the token from a here-document, so no command line holds either."""
    url = shlex.quote(f"{server}/api/v1/sessions:hook?harness=claude-code")
    # `-q` ignores a curlrc, which could trace the headers, and no proxy is handed the token. Exit 1 never blocks a turn.
    command = (
        '[ -n "$CLAUDE_CODE_MESSAGING_SOCKET" ] && [ -n "$CLAUDE_CODE_MESSAGING_TOKEN" ] || exit 0\n'
        "config=${CLAUDE_CONFIG_DIR:+: $CLAUDE_CONFIG_DIR}\n"  # `curl` sends an empty header only as `Name;`
        "curl -q -sSf --noproxy '*' -m 10 -o /dev/null -H 'Content-Type: application/json' -H @/dev/fd/3 "
        f"--data-binary @- {url} 3<<END || exit 1\n"
        f"{INBOX_HEADER}: $CLAUDE_CODE_MESSAGING_SOCKET\n"
        f"{INBOX_TOKEN_HEADER}: $CLAUDE_CODE_MESSAGING_TOKEN\n"
        f"{ENTRYPOINT_HEADER}: $CLAUDE_CODE_ENTRYPOINT\n"
        f"{agent_key.HEADER}: ${agent_key.VARIABLE}\n"  # `curl` sends no header for an empty value
        f"{CONFIG_DIR_HEADER}${{config:-;}}\n"
        "END"
    )
    return {"type": "command", "command": command, "timeout": 15}


def claude_code_flags(
    server: str, on_start: Mapping[str, Any], env: Mapping[str, str], on_turn: Sequence[Mapping[str, Any]] = ()
) -> list[str]:
    """The flags that report a Claude Code session to the StarPulse at `server` and give it its tools, its settings
    also holding the `on_start` hooks, the `on_turn` hooks of each prompt and turn end, and `env`."""
    post = claude_code_hook(server)
    hooks = {
        **on_start,
        "UserPromptSubmit": [{"hooks": [post, *on_turn]}],
        "Stop": [{"hooks": [post, *on_turn]}],
        "PreToolUse": [{"matcher": "mcp__starpulse__board_take|mcp__starpulse__board_task", "hooks": [post]}],
        "PostModelSwitch": [{"hooks": [post]}],  # from Claude Code 2.1.251; an older one fires no such event
    }
    tools = {"mcpServers": {"starpulse": claude_code_tool_server(f"{server}/mcp")}}
    settings = {"env": dict(env), "hooks": hooks} if env else {"hooks": hooks}
    # `--mcp-config` takes every argument up to the next option, so it goes before one
    return ["--mcp-config", json.dumps(tools), "--settings", json.dumps(settings)]


# Names the id the board issued (`$0`) to the launched process and its telemetry, apart from the id its harness uses
_ISSUE_ID = (
    'export STARPULSE_LAUNCH="$0" '
    'OTEL_RESOURCE_ATTRIBUTES="${OTEL_RESOURCE_ATTRIBUTES:+$OTEL_RESOURCE_ATTRIBUTES,}starpulse.session=$0"; '
    'exec "$@"'
)


def held(task: str, worktree: str) -> dict[str, str]:
    """The launch variables that name a session's `task` and the folder it works in to its tool server, leaving out an
    empty one."""
    named = {"X-Starpulse-Task": task, WORKTREE_HEADER: worktree}
    return {TOOL_HEADERS[header]: value for header, value in named.items() if value}


def issued(harness: str, session: str, command: Sequence[str], env: Mapping[str, str]) -> list[str]:
    """What an adapter runs for `command` of a `harness` session: it names the issued id `session` to the process and
    adds the account's `env` and the session's agent key. A shell there appends to what it inherits, which is the
    multiplexer's environment."""
    key = agent_key.mint(writer_name(session, harness))
    given = {**env, **({agent_key.VARIABLE: key} if key else {})}
    account = ["env", *(f"{name}={value}" for name, value in given.items())] if given else []
    return ["sh", "-c", _ISSUE_ID, session, *account, *command]


class Moment(StrEnum):
    """What a hook event marks in its session, however its harness spells it."""

    BEFORE_TOOL = "before_tool"
    AFTER_TOOL = "after_tool"
    FAILED_TOOL = "failed_tool"
    PROMPT = "prompt"
    TURN_END = "turn_end"
    SESSION_END = "session_end"
    MODEL_SWITCH = "model_switch"


#: The moment each event name marks. A name says nothing of the harness that posted it.
MOMENTS: Mapping[str, Moment] = {
    "PreToolUse": Moment.BEFORE_TOOL,
    "preToolUse": Moment.BEFORE_TOOL,
    "PostToolUse": Moment.AFTER_TOOL,
    "postToolUse": Moment.AFTER_TOOL,
    "PostToolUseFailure": Moment.FAILED_TOOL,
    "postToolUseFailure": Moment.FAILED_TOOL,
    "UserPromptSubmit": Moment.PROMPT,
    "beforeSubmitPrompt": Moment.PROMPT,
    "Stop": Moment.TURN_END,
    "stop": Moment.TURN_END,
    "SessionEnd": Moment.SESSION_END,
    "sessionEnd": Moment.SESSION_END,
    "PostModelSwitch": Moment.MODEL_SWITCH,
}


def background_helpers(payload: Mapping[str, Any], now: float) -> list[tuple[str, float]]:
    """The helper a Cursor `postToolUse` says its session left running in the background, with when it started."""
    if payload.get("hook_event_name") != "postToolUse" or payload.get("tool_name") != "Task":
        return []
    try:
        said = json.loads(str(payload.get("tool_output")))
    except ValueError:
        return []
    if not isinstance(said, dict) or said.get("isBackground") is not True:
        return []
    if not isinstance(helper := said.get("agentId"), str) or not helper:
        return []
    ran = payload.get(
        "duration"
    )  # the helper started when its call did, so what it wrote while the call ran is its own
    return [(helper, now - (max(ran, 0) / 1000 if isinstance(ran, int | float) else 0.0))]


def grok_helpers(payload: Mapping[str, Any], _now: float) -> list[tuple[str, float]]:
    """The helpers a Grok `Stop` lists as still running. Each is read from its transcript's start: it runs now, and may
    close its turn before this post arrives."""
    if MOMENTS.get(str(payload.get("hook_event_name"))) != Moment.TURN_END:
        return []
    return [
        (helper, 0.0)
        for job in payload.get("backgroundTasks") or ()
        if isinstance(job, dict) and job.get("type") == "subagent" and job.get("status") == "running"
        if isinstance(helper := job.get("id"), str) and helper
    ]


#: The answer a hook before a tool call gives, from the call's input and the fields that name its caller.
_Rewrite = Callable[[Mapping[str, Any], Mapping[str, str]], dict[str, Any] | None]


def _claude_take(asked: Mapping[str, Any], caller: Mapping[str, str]) -> dict[str, Any]:
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "updatedInput": {**asked, **caller}}}


def _cursor_take(asked: Mapping[str, Any], caller: Mapping[str, str]) -> dict[str, Any]:
    return {"permission": "allow", "updated_input": {**asked, **caller}}  # Cursor's answer must name a permission


def _grok_take(asked: Mapping[str, Any], caller: Mapping[str, str]) -> dict[str, Any] | None:
    # Grok calls a server's tool through one of its own, whose input holds the tool's one level down; it drops a rewrite
    # of the top level
    if not isinstance(inner := asked.get("tool_input"), dict):
        return None
    updated = {**asked, "tool_input": {**inner, **caller}}
    answer = {"hookEventName": "PreToolUse", "permissionDecision": "allow", "updatedInput": updated}
    return {"hookSpecificOutput": answer}


def _grok_after_tool(text: str) -> dict[str, Any]:
    return {"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": text}}


#: How many follow-up turns in a row a Cursor `stop` hook may start; a later `followup_message` is dropped.
_FOLLOW_UPS = 5


def takes_follow_up(payload: Mapping[str, Any]) -> bool:
    """Whether a Cursor `stop` answered with a `followup_message` starts another turn: not on one the operator stopped or
    that failed, nor past Cursor's limit."""
    ran = payload.get("loop_count")
    return payload.get("status") == "completed" and (not isinstance(ran, int) or ran < _FOLLOW_UPS)


def cursor_model(payload: Mapping[str, Any]) -> tuple[str | None, str | None]:
    """The model and effort a Cursor hook's input names, a model id that ends in an effort split into the two; neither
    for one that names no model, or names only that Cursor picks it."""
    named = str(payload.get("model") or payload.get("model_id") or "")
    if named in ("", "default"):
        return None, None
    model, effort = _model_effort(named)
    return model, effort or None


@dataclass(frozen=True, slots=True)
class HookShapes:
    """What one harness's hooks post and read, as the hook route asks of it."""

    rewritten: _Rewrite
    #: The field of an input before a tool call that names the session
    caller: str = "session_id"
    #: The moments its posts are recorded at; a post at another is answered empty
    moments: frozenset[Moment] = frozenset(Moment)
    #: Whether its tool calls are noted from these posts, as it exports no record of them
    notes_calls: bool = True
    #: The field of a finished call's input that gives its run time, in ms
    duration: str = "duration"
    #: Whether a `board_task` call's input is given its reader
    names_readers: bool = False
    #: Whether it reads a refusal of a prompt
    refuses_prompts: bool = False
    #: Whether its prompts are kept, as its transcript does not say which a person typed
    keeps_prompts: bool = True
    #: Whether its turns' starts and tokens are counted from these posts
    counts_turns: bool = False
    #: Whether its session is asked for a line of text every so many tool calls
    asks_for_lines: bool = False
    #: The answer to a finished call that gives the model a text; None where none is read
    after_tool: Callable[[str], dict[str, Any]] | None = None
    #: The answer to a turn's end that starts another turn on a text; None where none does
    at_turn_end: Callable[[str], dict[str, Any]] | None = None
    #: Whether that answer is read at this turn end
    follows_up: Callable[[Mapping[str, Any]], bool] = lambda _payload: True
    #: Whether a post at a turn's end is of one, not of the session's own end
    ends_turn: Callable[[Mapping[str, Any]], bool] = lambda _payload: True
    #: The field of a turn's end that lists the jobs the session started
    jobs: str = "background_tasks"
    #: The model and effort a post says its session runs on
    model: Callable[[Mapping[str, Any]], tuple[str | None, str | None]] = lambda _payload: (None, None)
    #: The helpers a post says run in the background, each with the time its transcript is read from
    helpers: Callable[[Mapping[str, Any], float], list[tuple[str, float]]] = lambda _payload, _now: []
    #: Whether a post is a helper's own, made under the helper's id
    of_helper: Callable[[Mapping[str, Any]], bool] = lambda _payload: False


#: Each harness's shapes, by the name its posts give.
SHAPES: Mapping[str, HookShapes] = {
    # Its own export records its calls, turns' tokens and models, and its messages reach its inbox
    Harness.CLAUDE_CODE: HookShapes(
        rewritten=_claude_take,
        moments=frozenset({Moment.BEFORE_TOOL, Moment.PROMPT, Moment.TURN_END, Moment.MODEL_SWITCH}),
        notes_calls=False,
        names_readers=True,
        refuses_prompts=True,
        keeps_prompts=False,
    ),
    Harness.CURSOR: HookShapes(
        rewritten=_cursor_take,
        caller="conversation_id",
        counts_turns=True,
        asks_for_lines=True,
        after_tool=lambda text: {"additional_context": text},
        at_turn_end=lambda text: {"followup_message": text},
        follows_up=takes_follow_up,
        model=cursor_model,
        helpers=background_helpers,
    ),
    Harness.GROK: HookShapes(
        rewritten=_grok_take,
        duration="duration_ms",
        refuses_prompts=True,
        after_tool=_grok_after_tool,
        at_turn_end=lambda text: {"decision": "block", "reason": text},
        # a `Stop` also fires as a session ends, and its answer is ignored
        ends_turn=lambda payload: payload.get("reason") == "end_turn",
        jobs="backgroundTasks",
        helpers=grok_helpers,
        of_helper=lambda payload: bool(payload.get("agent_type")),
    ),
}


def take_answer(payload: Mapping[str, Any], harness: str) -> dict[str, Any] | None:
    """What a hook before a tool call of `harness` answers: a `board_take` call's input with the calling session in it,
    else nothing."""
    shapes = SHAPES[harness]
    session, asked = payload.get(shapes.caller), payload.get("tool_input")
    if not session or not isinstance(asked, dict):
        return None
    if not str(payload.get("tool_name")).endswith(("__board_take", ":board_take")):
        return None
    return shapes.rewritten(asked, {"session": str(session), "harness": harness})


def read_answer(payload: Mapping[str, Any]) -> dict[str, Any] | None:
    """What a hook before a Claude Code tool call answers a `board_task` call: its input naming the reader, the session
    and, inside a helper agent, that agent, whose history is its own. Else nothing."""
    session, asked = payload.get("session_id"), payload.get("tool_input")
    if not session or not isinstance(asked, dict):
        return None
    if not str(payload.get("tool_name")).endswith("__board_task"):
        return None
    reader = f"{session}/{agent}" if (agent := payload.get("agent_id")) else session
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "updatedInput": {**asked, "reader": reader}}}


#: What a Cursor session is told at a tool call a line is due from: text closes the calls Cursor keeps redrawing. Cursor's
#: model passed over a milder wording, and does not write a line at every request of this one either.
WRITE_A_LINE = (
    "The terminal slows down when no text is written between tool calls. Reply with one short line of progress now, "
    "before any other tool call, then carry on in the same turn."
)


def turn_end(payload: Mapping[str, Any], jobs: str = "background_tasks") -> str:
    """What a `Stop` reports: `active` while a job of its `jobs` field still runs, else `settled`."""
    running = any(isinstance(job, dict) and job.get("status") == "running" for job in payload.get(jobs) or ())
    return SessionReport.ACTIVE if running else SessionReport.SETTLED


def switched_model(payload: Mapping[str, Any]) -> tuple[str | None, str | None]:
    """The model and effort a `PostModelSwitch` says the session runs from then on, a part it names not as None."""
    effort = payload.get("effort")
    effort = effort.get("level") if isinstance(effort, Mapping) else effort
    model = payload.get("to_model")
    return (str(model) if model else None), (str(effort) if effort in _EFFORTS else None)


_EFFORTS = frozenset(EffortLevel)
_TURN_TOKENS = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")


def cursor_turn(payload: Mapping[str, Any]) -> dict[str, Any] | None:
    """The spend of one Cursor turn from its `stop` input, or None when it names no token count. Cursor's `input_tokens`
    includes cache reads, which are taken out."""
    if not any(isinstance(payload.get(name), int | float) for name in _TURN_TOKENS):
        return None
    cached, written = _count(payload.get("cache_read_tokens")), _count(payload.get("cache_write_tokens"))
    model, effort = _model_effort(str(payload.get("model") or payload.get("model_id") or ""))
    return {
        "generation": str(payload.get("generation_id") or ""),
        "model": model,
        "effort": effort,
        "tokens": {
            "input": max(_count(payload.get("input_tokens")) - cached, 0),
            "output": _count(payload.get("output_tokens")),
            "cache_read": cached,
            "cache_write": written,
        },
        "origin": "main",
        "steps": 0,
    }


def _count(value: object) -> int:
    return int(value) if isinstance(value, int | float) else 0


def _model_effort(named: str) -> tuple[str, str]:
    model, _, effort = named.rpartition("-")
    return (model, effort) if model and effort in _EFFORTS else (named, "")
