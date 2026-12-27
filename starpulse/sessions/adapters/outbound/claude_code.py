"""Claude Code as the configured harness: its session records, transcripts, inbox sockets and launch command."""

import json
import math
import re
import shlex
import sys
import time
from collections.abc import Callable, Collection, Mapping, Sequence
from pathlib import Path
from typing import Any
from uuid import uuid4

lazy import psutil

from starpulse.contracts.sessions.harness import Harness
from starpulse.event_log import claude_sessions
from starpulse.harness.adapters.outbound.claude import ClaudeHarness
from starpulse.sessions import hook_rules
from starpulse.sessions.adapters.outbound import claude_code_notify, claude_code_usage
from starpulse.sessions.adapters.outbound.cgroup_freeze import CgroupFreezer
from starpulse.sessions.adapters.outbound.claude_code_identity import ClaudeCodeIdentity
from starpulse.sessions.ports.harness import Ability, Account, RunningSession
from starpulse.sessions.ports.notify import Line, Registration
from starpulse.sessions.ports.session import SessionRefused

#: A session record's `status` other than `idle`, with the reason a restart names.
_BUSY = {"busy": "a turn or tool call is running", "shell": "a background shell is running"}
#: Seconds a stopped session's process is given to exit.
_STOP_TIMEOUT_S = 30.0
#: A consumer named for a claude.ai URL holder: its bridge id.
_URL_HOLDER = re.compile(r"https_claude_ai_code_((?:session|cse)_\w+)")


class ClaudeCodeSessions:
    name: str = Harness.CLAUDE_CODE
    skills_dir = ClaudeHarness.skills_dir
    abilities: tuple[Ability, ...] = ("launch", "stop", "freeze", "watch", "push")
    reports_open = True

    def __init__(
        self, environ: Mapping[str, str], transcripts: str | None = None, freezer: CgroupFreezer | None = None
    ) -> None:
        self._freezer = freezer or CgroupFreezer()
        if not self._freezer.supported():
            self.abilities = tuple(ability for ability in self.abilities if ability != "freeze")
        self._sessions = claude_sessions.sessions_dir(environ)
        self.transcripts = Path(transcripts or claude_sessions.DEFAULT_TRANSCRIPTS).expanduser()
        self._launch = ClaudeHarness().launch
        self._written = claude_sessions.transcript_written(self.transcripts)
        self._entrypoint = claude_sessions.entrypoint_of(self._sessions)
        self._process = claude_sessions.live_process(self._sessions)
        self._socket = claude_sessions.live_socket(self._sessions)
        self._started = claude_sessions.live_started(self._sessions)
        self._socket_runs = claude_sessions.socket_runs(self._sessions)
        self._identity = ClaudeCodeIdentity(self._sessions)

    def accounts_with_room(self, accounts: Sequence[Account]) -> Sequence[Account]:
        return claude_code_usage.with_room(accounts, time.time())

    def identity(self) -> ClaudeCodeIdentity:
        return self._identity

    def new_session(self, run: Callable[..., Any], cwd: Path) -> str:
        return str(uuid4())  # `claude --session-id` takes the id the caller mints

    def launch(
        self, task: str, verb: str, agent: tuple[str, str | None] | None, session: str, server: str
    ) -> list[str]:
        # The line comes through the inbox, from the session's own start hook: a prompt on the command reads as typed.
        *command, line = self._launch(task, verb, agent, session)
        # `startup` alone: a `/clear`, a compaction or a resume would hand it the line again
        return [*command, *self._reporting("startup", [line], server)]

    def reopen(self, session: str, line: Path, server: str) -> list[str]:
        return ["claude", "--resume", session, *self._reporting("resume", ["--resumed", str(line)], server)]

    def _reporting(self, source: str, handed: list[str], server: str) -> list[str]:
        """The flags that report a session to the StarPulse at `server` and give it its tools; a `SessionStart` of
        `source` runs `session-hook` with `handed`."""
        say = shlex.join([sys.executable, "-I", "-m", "starpulse", "session-hook", *handed])
        hook = {"type": "command", "command": say, "timeout": 45}
        launched = hook_rules.TOOL_HEADERS[hook_rules.SESSION_HEADER]
        post = {
            "type": "http",
            "url": f"{server}/api/v1/sessions:hook?harness={self.name}",
            "headers": {hook_rules.SESSION_HEADER: f"${launched}"},
            "allowedEnvVars": [launched],
            "timeout": 45,
        }
        settings = {
            "hooks": {
                "SessionStart": [{"matcher": source, "hooks": [hook]}],
                "UserPromptSubmit": [{"hooks": [post]}],
                "Stop": [{"hooks": [post]}],
                "PreToolUse": [{"matcher": "mcp__starpulse__board_take", "hooks": [post]}],
            }
        }
        tools = {"mcpServers": {"starpulse": hook_rules.claude_code_tool_server(f"{server}/mcp")}}
        # `--mcp-config` takes every argument up to the next option, so it goes before one
        return ["--mcp-config", json.dumps(tools), "--settings", json.dumps(settings)]

    def activity(self, assignee: str, now: float) -> dict[str, Any]:
        return claude_sessions.session_activity_of(self.transcripts, self._sessions, assignee, now=now)

    def last_activity(self, session: str, now: float) -> dict[str, Any] | None:
        return claude_sessions.holder_activity(self.transcripts, self._sessions, session, now=now)

    def background_active_at(self, assignee: str) -> float | None:
        session = self.local_id(assignee)
        since = self._started(session) if session else None
        return None if since is None else claude_sessions.background_active_at(self.transcripts, session, since=since)

    def transcript_written(self, session: str) -> float | None:
        return self._written(session)

    def user_stopped(self, session: str) -> bool:
        return claude_sessions.user_stopped(self.transcripts, session)

    def entrypoint(self, session: str) -> str:
        return self._entrypoint(session)

    def local_id(self, session: str) -> str:
        return claude_sessions.local_id(self._sessions, session)

    def consumer_id(self, name: str) -> str:
        bridge = _URL_HOLDER.fullmatch(name)
        return self.local_id(f"https://claude.ai/code/{bridge[1]}") if bridge else ""

    def consumer_ids(self, names: Collection[str]) -> set[str]:
        bridges = [bridge[1] for name in names if (bridge := _URL_HOLDER.fullmatch(name))]
        return claude_sessions.local_ids(self._sessions, bridges)

    def process(self, session: str) -> tuple[str, int] | None:
        return self._process(session)

    def running_session(self, holder: str) -> RunningSession | None:
        record = claude_sessions.record_of(self._sessions, holder)
        if not record or not record.get("sessionId"):
            return None
        status = str(record.get("status") or "")
        changed = record.get("statusUpdatedAt")  # epoch milliseconds
        return RunningSession(
            str(record["sessionId"]),
            int(record["pid"]),
            str(record.get("cwd") or ""),
            _BUSY.get(status, ""),
            changed / 1000 if isinstance(changed, int | float) else math.inf,
        )

    def stop(self, running: RunningSession) -> None:
        try:
            process = psutil.Process(running.pid)
            process.terminate()
            process.wait(_STOP_TIMEOUT_S)
        except psutil.NoSuchProcess:
            return
        except psutil.TimeoutExpired as exc:
            raise SessionRefused(f"pid {running.pid} still runs {_STOP_TIMEOUT_S:.0f} s after SIGTERM") from exc

    def freeze(self, task: str, running: RunningSession) -> None:
        records = {int(record.stem) for record in self._sessions.glob("*.json") if record.stem.isdigit()}
        self._freezer.freeze(task, running.pid, records)

    def thaw(self, task: str) -> None:
        self._freezer.thaw(task)

    def socket(self, session: str) -> str | None:
        return self._socket(session)

    def socket_runs(self, socket: str) -> bool:
        return self._socket_runs(socket)

    def started(self, session: str) -> float | None:
        return self._started(session)

    def notifier(
        self,
        resume: Sequence[str],
        delivered: Callable[[str, Sequence[Line]], None],
        refresh: Callable[[Registration], bool] | None = None,
        *,
        env_of: Callable[[str], Mapping[str, str]],
        reopen: Callable[[Registration, str], bool] | None = None,
    ) -> claude_code_notify.ClaudeCodeNotifier:
        return claude_code_notify.ClaudeCodeNotifier(
            post=claude_code_notify.post_inbox,
            resume=claude_code_notify.resume_with(resume, env_of=env_of, reopen=reopen),
            alive=self._socket,
            now=time.monotonic,
            delivered=delivered,
            refresh=refresh,
        )

    def refresh_with(
        self,
        since: Callable[[], float | None],
        task_of: Callable[[str], str | None],
        restart: Callable[[str, str], bool] | None,
        listening: Callable[[str], bool],
    ) -> Callable[[Registration], bool] | None:
        return claude_code_notify.refresh_with(since, self.started, task_of, restart, listening) if restart else None

    def end_with(self, command: Sequence[str]) -> Callable[[str, str], bool] | None:
        return claude_code_notify.end_with(command)
