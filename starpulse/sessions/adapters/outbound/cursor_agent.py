"""Cursor Agent as the configured harness: its transcripts and launch command.

Cursor Agent keeps no per-process registry (unlike Claude Code's ``<sessions>/<pid>.json``): it has no inbox socket,
no entrypoint distinction and no bridge id of its own. Every method here that would need one answers honestly with
``None`` or empty rather than reading a process's ``/proc/<pid>/environ`` to guess at it.
"""

import json
import subprocess
import time
from collections.abc import Callable, Collection, Mapping, Sequence
from pathlib import Path
from typing import Any

from starpulse.contracts.events.adapter_records import StartFailedError
from starpulse.contracts.values.store_values import Activity
from starpulse.event_log.sessions import cursor_sessions
from starpulse.sessions.adapters.outbound import cursor_agent_notify
from starpulse.sessions.adapters.outbound.cursor_agent_identity import CursorAgentIdentity
from starpulse.sessions.ports.harness import Ability, Account, AccountUsage, RunningSession, Windows
from starpulse.sessions.ports.multiplexer import THIS_MACHINE, Multiplexer, SessionReach
from starpulse.sessions.ports.notify import Line, Registration
from starpulse.sessions.ports.session import SessionRefused

#: `status` knows only the stored sign-in and calls a machine that signs in by one of these variables signed out, so it
#: is not asked there.
_STATUS = (
    '[ -n "$CURSOR_API_KEY$CURSOR_API_KEY_FILE$CURSOR_AUTH_TOKEN$CURSOR_AUTH_TOKEN_FILE" ] || '
    "exec cursor-agent status --format json"
)


class CursorAgentSessions:
    name = "cursor"
    #: This project's Cursor sessions load skills from the same tree Claude Code does.
    skills_dir = ".claude/skills"
    #: No `watch` or `freeze`: it keeps no process registry to find a session's process by. It pushes by resuming the
    #: session, and stops by the `[bridge]` command.
    abilities: tuple[Ability, ...] = (Ability.LAUNCH, Ability.STOP, Ability.PUSH)
    reports_open = False  # no hook rides its launch command

    def __init__(self, environ: Mapping[str, str] | None = None, transcripts: str | None = None) -> None:
        self.transcripts = Path(transcripts or cursor_sessions.DEFAULT_TRANSCRIPTS).expanduser()
        self._written = cursor_sessions.transcript_written(self.transcripts)
        self._created: dict[str, float] = {}  # when this process made each chat: running before its first transcript

    def account_usage(self, account: Account, usage: Mapping[str, Windows]) -> AccountUsage:
        return AccountUsage()  # reports no room

    def identity(self) -> CursorAgentIdentity:
        return CursorAgentIdentity(self.transcripts)

    def new_session(self, run: Callable[..., Any], cwd: Path) -> str:
        # cursor-agent takes no id for a new chat but mints one, which `--resume` then opens.
        try:
            done = run(
                ["cursor-agent", "create-chat"], cwd=cwd, capture_output=True, text=True, check=False, timeout=60
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise StartFailedError(f"cursor-agent could not create a chat: {exc}") from exc
        chat = done.stdout.strip()
        if done.returncode != 0 or not chat:
            cause = done.stderr.strip() or f"exit {done.returncode}"
            raise StartFailedError(f"cursor-agent could not create a chat: {cause}")
        self._created[chat] = time.time()
        return chat

    def trust(self, env: Mapping[str, str], folder: Path) -> None:
        pass  # its launch passes `--force`

    def login(self, run: Callable[..., Any], cwd: Path) -> str | None:
        command = ["sh", "-c", _STATUS]
        done = run(command, cwd=cwd, capture_output=True, text=True, check=False, timeout=60)
        try:
            said = json.loads(done.stdout)
            return None if said["status"] == "unauthenticated" else str(said["userInfo"]["userId"])
        except ValueError, KeyError, TypeError:
            return ""

    def worktree_remove(self, session: str) -> list[str]:
        return []  # `cursor-agent` removes no worktree

    def launch(
        self,
        task: str,
        verb: str,
        agent: tuple[str, str | None] | None,
        session: str,
        server: str,
        hold: Callable[[str], None] | None = None,  # Cursor takes no message: its line is its prompt
        worktree: str = "",
        text: str = "",
    ) -> list[str]:
        # --force skips the interactive allowlist stall in a non-interactive terminal. Cursor's model ids carry their
        # effort, so only the model of `agent` is passed.
        model = ["--model", agent[0]] if agent else []
        own = ["--worktree", worktree] if worktree else []
        line = f"{verb} {task}\n{text}" if text else f"{verb} {task}"
        return ["cursor-agent", "--resume", session, *model, *own, "--force", line]

    def conversation(self, session: str, run: Callable[..., Any], cwd: Path) -> Path | None:
        return None

    def reopen(self, session: str, line: Path | None, server: str, prompt: str = "") -> list[str] | None:
        return None  # its launch is its resume, and nothing here stops or ends a Cursor session to reopen

    def activity(self, assignee: str, now: float) -> dict[str, Any]:
        session = self.local_id(assignee)
        found = cursor_sessions.session_activity(self.transcripts, session, now=now) if session else None
        return {**found, "session": session} if found else {"state": Activity.UNKNOWN}

    def last_turns(self, asked: Sequence[tuple[str, float | None]], now: float) -> list[str | None]:
        found = (cursor_sessions.session_activity(self.transcripts, session, now=now) for session, _ in asked)
        return [activity["last_turn_at"] if activity else None for activity in found]

    def background_active_at(self, assignee: str) -> float | None:
        return None  # Cursor's transcript records no background command's launch or exit

    def transcript_written(self, session: str) -> float | None:
        return self._written(session)

    def user_stopped(self, session: str) -> bool:
        return False  # no Cursor session is stopped or resumed on a prompt here

    def user_wrote_at(self, session: str, since: float) -> float | None:
        return None  # its transcript does not say who wrote a prompt

    def entrypoint(self, session: str) -> str:
        return "cli" if self.identity().live(session) else ""

    def local_id(self, session: str) -> str:
        made = self._created.get(session, -cursor_sessions.LIVE_WINDOW_S)
        unwritten = time.time() - made < cursor_sessions.LIVE_WINDOW_S and self._written(session) is None
        return session if unwritten or self.identity().live(session) else ""

    def consumer_id(self, name: str) -> str:
        return ""  # Cursor conversations carry no holder URL a consumer could name.

    def consumer_ids(self, names: Collection[str]) -> set[str]:
        return set()

    def process(self, session: str) -> tuple[str, int] | None:
        return None  # no per-process registry, and a pid is never found by reading another process's environ.

    def running_session(self, holder: str) -> RunningSession | None:
        return None  # no per-process registry names the process to stop

    def stop(self, running: RunningSession) -> None:
        raise SessionRefused("Cursor Agent keeps no process registry, so no session of its is stopped")

    def freeze(self, task: str, running: RunningSession) -> None:
        raise SessionRefused("Cursor Agent keeps no process registry, so no session of its is frozen")

    def thaw(self, task: str) -> None:
        raise SessionRefused("Cursor Agent keeps no process registry, so no session of its is thawed")

    def freeze_through(self, task: str, sessions: Sequence[str], route: Multiplexer) -> None:
        raise SessionRefused("Cursor Agent sessions cannot be frozen")

    def thaw_through(self, task: str, route: Multiplexer) -> None:
        raise SessionRefused("Cursor Agent sessions cannot be thawed")

    def socket(self, session: str) -> str | None:
        return None  # Cursor Agent opens no inbox socket.

    def socket_runs(self, socket: str) -> bool:
        return False

    def notifier(
        self,
        resume: Sequence[str],
        delivered: Callable[[str, Sequence[Line]], None],
        refresh: Callable[[Registration], bool] | None = None,
        *,
        env_of: Callable[[str], Mapping[str, str]],
        reopen: Callable[[Registration, str], bool] | None = None,
        routes: SessionReach = THIS_MACHINE,
    ) -> cursor_agent_notify.CursorAgentNotifier:
        return cursor_agent_notify.CursorAgentNotifier(
            resume=cursor_agent_notify.resume_through(routes, cursor_agent_notify.resume_with(resume, env_of)),
            now=time.monotonic,
            delivered=delivered,
        )

    def refresh_with(
        self,
        since: Callable[[], float | None],
        task_of: Callable[[str], str | None],
        restart: Callable[[str, str], bool] | None,
        listening: Callable[[str], bool],
    ) -> Callable[[Registration], bool] | None:
        return None  # no per-process registry, so no process start to compare.

    def end_with(self, command: Sequence[str]) -> Callable[[str, str], bool] | None:
        return cursor_agent_notify.end_with(command)
