"""Cursor Agent as the configured harness: its transcripts and launch command.

Cursor Agent keeps no per-process registry (unlike Claude Code's ``<sessions>/<pid>.json``): it has no inbox socket,
no entrypoint distinction and no bridge id of its own. Every method here that would need one answers honestly with
``None`` or empty rather than reading a process's ``/proc/<pid>/environ`` to guess at it.
"""

import json
import logging
import subprocess
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from starpulse.contracts.events.adapter_records import StartFailedError
from starpulse.event_log.sessions import cursor_sessions
from starpulse.sessions.adapters.outbound import transcript_records
from starpulse.sessions.adapters.outbound.cursor_agent import models as cursor_agent_models
from starpulse.sessions.adapters.outbound.cursor_agent import notify as cursor_agent_notify
from starpulse.sessions.adapters.outbound.cursor_agent.identity import CursorAgentIdentity
from starpulse.sessions.adapters.outbound.written_reads import WrittenReads
from starpulse.sessions.ports.harness import (
    FULL_AT,
    NO_MACHINE,
    Ability,
    Account,
    AccountUsage,
    DetectedModel,
    ModelsUnreadError,
    Reach,
    RunningSession,
    Windows,
    unreset,
    why_unlisted,
)
from starpulse.sessions.ports.multiplexer import NO_REACH, Multiplexer, MultiplexerError, SessionReach
from starpulse.sessions.ports.notify import Line, Registration
from starpulse.sessions.ports.session import SessionRefused

logger = logging.getLogger(__name__)

#: The posted pool Cursor's own models draw on, and the one every other vendor's model and `auto` do.
_OWN_POOL, _OTHER_POOL = "included", "other"
_OWN_MODELS = ("composer-", "grok-")

#: `status` knows only the stored sign-in and calls a machine that signs in by one of these variables signed out, so it
#: is not asked there.
_STATUS = (
    '[ -n "$CURSOR_API_KEY$CURSOR_API_KEY_FILE$CURSOR_AUTH_TOKEN$CURSOR_AUTH_TOKEN_FILE" ] || '
    "exec cursor-agent status --format json"
)


#: Succeeds where the machine holds a transcript of the chat `$1`.
_CHAT = 'ls "$HOME"/.cursor/projects/*/agent-transcripts/"$1"/"$1".jsonl'


class CursorAgentSessions:
    name = "cursor"
    #: This project's Cursor sessions load skills from the same tree Claude Code does.
    skills_dir = ".claude/skills"
    #: No `watch` or `freeze`: it keeps no process registry to find a session's process by. It pushes by resuming the
    #: session, and stops as the account's adapter that opened it closes it.
    abilities: tuple[Ability, ...] = (Ability.LAUNCH, Ability.STOP, Ability.PUSH)
    reports_open = False  # no hook rides its launch command
    #: Its message is on its command, and tmux refuses a command over 16 KiB, which the rest of the command shares.
    start_message_limit = 12_000

    def __init__(self, environ: Mapping[str, str] | None = None, transcripts: str | None = None) -> None:
        self.transcripts = Path(transcripts or cursor_sessions.DEFAULT_TRANSCRIPTS).expanduser()
        self._written = cursor_sessions.transcript_written(self.transcripts)
        self._far_written = WrittenReads(transcript_records.cursor_written_through)
        self._created: dict[str, float] = {}  # when this process made each chat: running before its first transcript

    def account_usage(self, account: Account, usage: Mapping[str, Windows], model: str | None = None) -> AccountUsage:
        """The fuller of the pools a session on `model` may draw on, by what was posted; a pool with no reading has room.
        A start naming no model runs Cursor's own default, which may draw on either."""
        if model is None:
            drawn = (_OWN_POOL, _OTHER_POOL)
        else:
            drawn = (_OWN_POOL if model.startswith(_OWN_MODELS) else _OTHER_POOL,)
        posted = unreset(usage.get(account.meter, {}), time.time())
        pools = [(posted[name]["used_percentage"], posted[name]["resets_at"], name) for name in drawn if name in posted]
        if not pools:
            return AccountUsage()
        used, resets, name = max(pools)
        full = used >= FULL_AT
        return AccountUsage(used, full, resets, name if full else "")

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

    def models(self, run: Callable[..., Any], cwd: Path) -> Sequence[DetectedModel]:
        command = ["cursor-agent", "--list-models"]
        done = run(command, cwd=cwd, capture_output=True, text=True, check=False, timeout=60)
        if done.returncode != 0:
            raise ModelsUnreadError(f"cursor-agent could not list its models: {why_unlisted(done)}")
        return cursor_agent_models.listed(done)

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

    def worktree_folder(self, folder: Path, worktree: str) -> Path | None:
        return None  # under its machine's home folder: the launch command names it there

    def launch(
        self,
        task: str,
        verb: str,
        agent: tuple[str, str | None] | None,
        session: str,
        server: str,
        hold: Callable[[str], None],  # Cursor takes no message: its line is its prompt
        worktree: str = "",
        text: str = "",
    ) -> list[str]:
        # --force skips the interactive allowlist stall in a non-interactive terminal.
        model = cursor_agent_notify.model_flags(agent)
        own = ["--worktree", worktree] if worktree else []
        line = f"{verb} {task}\n{text}" if text else f"{verb} {task}"
        command = ["cursor-agent", "--resume", session, *model, *own, "--force", line]
        return cursor_agent_notify.naming_worktree(command, worktree) if worktree else command

    def conversation(self, session: str, run: Callable[..., Any], cwd: Path) -> Path | None:
        # its chat is reopened in the folder it was launched in, once it has said anything
        chat = ["sh", "-c", _CHAT, "sh", session]
        done = run(chat, cwd=cwd, capture_output=True, text=True, check=False, timeout=60)
        return cwd if done.returncode == 0 else None

    def reopen(
        self,
        session: str,
        server: str,
        prompt: str = "",
        agent: tuple[str, str | None] | None = None,
    ) -> list[str] | None:
        model = cursor_agent_notify.model_flags(agent)
        command = ["cursor-agent", "--resume", session, *model, "--force", *([prompt] if prompt else [])]
        return cursor_agent_notify.naming_worktree(command)

    def command_prompt(self, command: Sequence[str]) -> str:
        return command[-1] if command[-2] == "--force" else ""  # where `launch` and `reopen` put it

    def last_message(
        self, session: str, reach: Reach = NO_MACHINE, turn: str = "", redraw: Callable[[], object] = lambda: None
    ) -> dict[str, str]:
        return {}  # its transcript stamps no message

    def last_turns(self, asked: Sequence[tuple[str, float]], now: float) -> list[str | None]:
        return [cursor_sessions.last_turn_at(self.transcripts, session) for session, _ in asked]

    def background_active_at(self, assignee: str, reach: Reach = NO_MACHINE) -> float | None:
        return None  # Cursor's transcript records no background command's launch or exit

    def helper_over(self, session: str, helper: str, since: float, reach: Reach = NO_MACHINE) -> bool:
        if cursor_sessions.transcript_path(self.transcripts, session) or not (machine := reach(session)):
            return cursor_sessions.helper_over(self.transcripts, session, helper, since)
        if not all(map(cursor_sessions.SESSION_ID.fullmatch, (session, helper))):
            return True
        account, route = machine
        try:
            found = transcript_records.cursor_helper_through(route, account.env, session, helper)
        except MultiplexerError as error:  # unread is not ended: the session's own end clears the helper
            logger.warning("cannot tell whether a helper of session %s still runs: %s", session, error)
            return False
        if found is None:
            return True
        age, lines = found
        # an age is counted on that machine's clock, in whole seconds, so the two clocks need not agree
        return age is not None and time.time() - age >= since - 1 and cursor_sessions.closed(lines)

    def transcript_written(self, session: str, reach: Reach = NO_MACHINE, since: float | None = None) -> float | None:
        return self._far_written(session, reach, since)

    def turn_over(self, session: str, reach: Reach = NO_MACHINE) -> bool:
        if cursor_sessions.transcript_path(self.transcripts, session) or not (machine := reach(session)):
            return cursor_sessions.turn_over(self.transcripts, session)
        if not cursor_sessions.SESSION_ID.fullmatch(session):
            return False
        account, route = machine
        try:
            lines = transcript_records.cursor_tail_through(route, account.env, session)
        except MultiplexerError as error:  # unread is not over: no session is cut off on a guess
            logger.warning("cannot tell whether the turn of session %s is over: %s", session, error)
            return False
        return cursor_sessions.closed(lines)

    def user_stopped_through(
        self, session: str, route: Multiplexer, env: Mapping[str, str], *, spare_jobs: bool = False
    ) -> float | None:
        return None

    def user_wrote_at(self, session: str, since: float) -> float | None:
        return None  # its transcript does not say who wrote a prompt: `typed_prompts` does

    def user_wrote_through(
        self, session: str, route: Multiplexer, env: Mapping[str, str], *, since: float
    ) -> float | None:
        return None

    def owner(
        self, session: str, accounts: Sequence[Account], route_of: Callable[[Account], Multiplexer | None]
    ) -> Account | None:
        return None  # Cursor's transcript names no account

    def local_id(self, session: str) -> str:
        made = self._created.get(session, -cursor_sessions.LIVE_WINDOW_S)
        unwritten = time.time() - made < cursor_sessions.LIVE_WINDOW_S and self._written(session) is None
        return session if unwritten or self.identity().live(session) else ""

    def runs(self, session: str) -> bool:
        return False  # Cursor Agent lists no running sessions; `identity` reads what it writes

    def processes(self, fresh: bool = False) -> None:
        return None

    def listed_through(self, route: Multiplexer, env: Mapping[str, str]) -> None:
        return None

    def runs_through(self, session: str, route: Multiplexer, env: Mapping[str, str]) -> bool:
        try:
            age = transcript_records.cursor_written_through(route, env, session)
        except MultiplexerError as error:  # unread is not ended
            logger.warning("cannot tell whether session %s runs: %s", session, error)
            return True
        return age is not None and age <= cursor_sessions.LIVE_WINDOW_S

    def named(self, session: str) -> str:
        return ""

    def running_session(self, holder: str) -> RunningSession | None:
        return None  # nothing names the process to stop

    def stop(self, running: RunningSession) -> None:
        raise SessionRefused("Cursor Agent lists no running sessions, so no session of its is stopped")

    def freeze_through(self, task: str, sessions: Sequence[str], route: Multiplexer) -> None:
        raise SessionRefused("Cursor Agent sessions cannot be frozen")

    def thaw_through(self, task: str, route: Multiplexer) -> None:
        raise SessionRefused("Cursor Agent sessions cannot be thawed")

    def notifier(
        self,
        delivered: Callable[[str, Sequence[Line]], None],
        refresh: Callable[[Registration], bool] | None = None,
        *,
        reopen: Callable[[Registration, str], bool] | None = None,
        routes: SessionReach = NO_REACH,
        agent: Callable[[str], tuple[str, str | None] | None] = lambda session: None,
    ) -> cursor_agent_notify.CursorAgentNotifier:
        return cursor_agent_notify.CursorAgentNotifier(
            resume=cursor_agent_notify.resume_through(routes, agent, self.turn_over),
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
        return None  # nothing says when a session's process started
