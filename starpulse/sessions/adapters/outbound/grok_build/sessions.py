"""Grok Build as a harness: what it writes of its sessions, and its launch command.

A session runs under an id StarPulse makes, which `--session-id` takes and `-r` reopens. Grok drops the text a startup
hook prints, so startup text rides the launch command, as `--rules`.
"""

import json
import os
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from starpulse.event_log.sessions import grok_sessions
from starpulse.sessions.adapters.outbound import transcript_records
from starpulse.sessions.adapters.outbound.grok_build import models as grok_models
from starpulse.sessions.adapters.outbound.grok_build import notify as grok_notify
from starpulse.sessions.adapters.outbound.grok_build.identity import GrokBuildIdentity
from starpulse.sessions.adapters.outbound.resumed_sessions import ResumedSessions
from starpulse.sessions.ports.harness import (
    Account,
    AccountUsage,
    DetectedModel,
    ModelsUnreadError,
    Windows,
    why_unlisted,
)
from starpulse.sessions.ports.multiplexer import Multiplexer, SessionReach
from starpulse.sessions.ports.notify import Registration

#: `whoami` calls a machine that signs in by this variable signed out, so it is not asked there.
_STATUS = '[ -n "$XAI_API_KEY" ] || exec grok whoami --format json'
#: Succeeds where the machine has a folder for the session `$1`.
_SESSION = 'ls -d "${GROK_HOME:-$HOME/.grok}"/agent-host/sessions/"$1"'


class GrokBuildSessions(ResumedSessions):
    name = "grok"
    product = "Grok Build"
    last_flag = "--always-approve"
    saved_after_launch = True

    def __init__(self, environ: Mapping[str, str] | None = None, transcripts: str | None = None) -> None:
        super().__init__(transcript_records.grok_written_through)
        home = (os.environ if environ is None else environ).get("GROK_HOME") or "~/.grok"
        self.transcripts = Path(transcripts or f"{home}/agent-host/projects").expanduser()
        self._agents = self.transcripts.parent

    def account_usage(self, account: Account, usage: Mapping[str, Windows], model: str | None = None) -> AccountUsage:
        return AccountUsage()  # nothing posts its usage, so every account has room

    def identity(self) -> GrokBuildIdentity:
        return GrokBuildIdentity(self._agents)

    def new_session(self, run: Callable[..., Any], cwd: Path) -> str:
        session = str(uuid.uuid4())
        self._created[session] = time.time()
        return session

    def models(self, run: Callable[..., Any], cwd: Path) -> Sequence[DetectedModel]:
        done = run(["grok", "models"], cwd=cwd, capture_output=True, text=True, check=False, timeout=60)
        if done.returncode != 0:
            raise ModelsUnreadError(f"grok could not list its models: {why_unlisted(done)}")
        return grok_models.listed(done)

    def login(self, run: Callable[..., Any], cwd: Path) -> str | None:
        done = run(["sh", "-c", _STATUS], cwd=cwd, capture_output=True, text=True, check=False, timeout=60)
        try:
            # warning lines may come before the JSON
            said = json.loads(done.stdout[done.stdout.index("{") :])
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
        hold: Callable[[str], None],  # Grok takes no message: its line is its prompt
        worktree: str = "",
        text: str = "",
        quiet: bool = False,
    ) -> list[str]:
        rules = ["--rules", text] if text else []
        model = grok_models.model_flags(agent)
        prompt = [] if quiet else [f"{verb} {task}"]
        command = ["grok", "--session-id", session, *model, *rules, *grok_notify.UNATTENDED, *prompt]
        return grok_notify.naming_worktree(command, worktree) if worktree else command

    def conversation(self, session: str, run: Callable[..., Any], cwd: Path) -> Path | None:
        # its session is reopened in the folder it was launched in, once Grok has made its folder
        command = ["sh", "-c", _SESSION, "sh", session]
        done = run(command, cwd=cwd, capture_output=True, text=True, check=False, timeout=60)
        return cwd if done.returncode == 0 else None

    def reopen(
        self,
        session: str,
        server: str,
        prompt: str = "",
        agent: tuple[str, str | None] | None = None,
    ) -> list[str] | None:
        return grok_notify.reopening(session, agent, prompt)

    def _written(self, session: str) -> float | None:
        return grok_sessions.written(self._agents, session)

    def _holds(self, session: str) -> bool:
        return self._written(session) is not None

    def _turn_over_here(self, session: str) -> bool:
        return grok_sessions.turn_over(self._agents, session)

    def _turn_over_far(self, route: Multiplexer, env: Mapping[str, str], session: str) -> bool:
        return transcript_records.grok_over_through(route, env, session)

    def _helper_over_here(self, session: str, helper: str, since: float) -> bool:
        # a session with no folder here has no helper to read, so each reads ended
        return not self._holds(session) or grok_sessions.helper_over(self._agents, session, helper, since)

    def _helper_far(
        self, route: Multiplexer, env: Mapping[str, str], session: str, helper: str
    ) -> tuple[int | None, list[str]] | None:
        return transcript_records.grok_helper_through(route, env, session, helper)

    def _last_turn_at(self, session: str) -> str | None:
        return grok_sessions.last_turn_at(self._agents, session)

    def _resume(
        self, routes: SessionReach, agent: Callable[[str], tuple[str, str | None] | None]
    ) -> Callable[[Registration, str], bool]:
        return grok_notify.resume_through(routes, agent, self.turn_over)
