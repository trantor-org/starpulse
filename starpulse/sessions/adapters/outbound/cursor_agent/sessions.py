"""Cursor Agent as the configured harness: its transcripts and launch command.

Cursor Agent keeps no per-process registry (unlike Claude Code's ``<sessions>/<pid>.json``): it has no inbox socket,
no entrypoint distinction and no bridge id of its own, so `ResumedSessions` answers what would need one.
"""

import json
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
from starpulse.sessions.adapters.outbound.resumed_sessions import ResumedSessions
from starpulse.sessions.ports.harness import (
    FULL_AT,
    Account,
    AccountUsage,
    DetectedModel,
    ModelsUnreadError,
    Windows,
    unreset,
    why_unlisted,
)
from starpulse.sessions.ports.multiplexer import Multiplexer, SessionReach
from starpulse.sessions.ports.notify import Registration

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


class CursorAgentSessions(ResumedSessions):
    name = "cursor"
    product = "Cursor Agent"
    last_flag = "--force"

    def __init__(self, environ: Mapping[str, str] | None = None, transcripts: str | None = None) -> None:
        super().__init__(transcript_records.cursor_written_through)
        self.transcripts = Path(transcripts or cursor_sessions.DEFAULT_TRANSCRIPTS).expanduser()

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
        quiet: bool = False,
    ) -> list[str]:
        # --force skips the interactive allowlist stall in a non-interactive terminal.
        model = cursor_agent_notify.model_flags(agent)
        own = ["--worktree", worktree] if worktree else []
        line = f"{verb} {task}\n{text}" if text else f"{verb} {task}"
        command = ["cursor-agent", "--resume", session, *model, *own, "--force", *([] if quiet else [line])]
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

    def _written(self, session: str) -> float | None:
        return cursor_sessions.transcript_written(self.transcripts)(session)

    def _holds(self, session: str) -> bool:
        return cursor_sessions.transcript_path(self.transcripts, session) is not None

    def _turn_over_here(self, session: str) -> bool:
        return cursor_sessions.turn_over(self.transcripts, session)

    def _turn_over_far(self, route: Multiplexer, env: Mapping[str, str], session: str) -> bool:
        return cursor_sessions.closed(transcript_records.cursor_tail_through(route, env, session))

    def _helper_over_here(self, session: str, helper: str, since: float) -> bool:
        return cursor_sessions.helper_over(self.transcripts, session, helper, since)

    def _helper_far(
        self, route: Multiplexer, env: Mapping[str, str], session: str, helper: str
    ) -> tuple[int | None, list[str]] | None:
        return transcript_records.cursor_helper_through(route, env, session, helper)

    def _last_turn_at(self, session: str) -> str | None:
        return cursor_sessions.last_turn_at(self.transcripts, session)

    def _resume(
        self, routes: SessionReach, agent: Callable[[str], tuple[str, str | None] | None]
    ) -> Callable[[Registration, str], bool]:
        return cursor_agent_notify.resume_through(routes, agent, self.turn_over)
