"""Claude Code as the configured harness: its listing of what runs, its transcripts, inboxes and launch command."""

import json
import shlex
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path, PurePosixPath
from typing import Any
from uuid import uuid4

lazy import psutil

from starpulse.contracts.events.adapter_records import StartFailedError
from starpulse.contracts.sessions.harness import Harness
from starpulse.event_log.sessions import claude_sessions
from starpulse.harness.model.claude import ClaudeHarness, model_flags
from starpulse.sessions import hook_rules
from starpulse.sessions.adapters.outbound import cgroup_freeze
from starpulse.sessions.adapters.outbound.cgroup_freeze import CgroupFreezer
from starpulse.sessions.adapters.outbound.claude_code import notify as claude_code_notify
from starpulse.sessions.adapters.outbound.claude_code import trust as claude_code_trust
from starpulse.sessions.adapters.outbound.claude_code import usage as claude_code_usage
from starpulse.sessions.adapters.outbound.claude_code.listing import ClaudeCodeListing, listing_of
from starpulse.sessions.ports.harness import Ability, Account, AccountUsage, RunningSession, Windows
from starpulse.sessions.ports.multiplexer import THIS_MACHINE, Multiplexer, MultiplexerError, SessionReach, called_for
from starpulse.sessions.ports.notify import Line, Registration
from starpulse.sessions.ports.session import SessionRefused

#: How old a listing may be and still name a session, seconds: each telemetry export of an unbound session asks.
_NAMED_FOR_S = 60.0
#: Seconds a stopped session's process is given to exit.
_STOP_TIMEOUT_S = 30.0
#: Prints the folder the conversation `$1` began in, the only one Claude Code resumes it from; fails when its transcript
#: or that folder is gone.
_FOLDER_OF = """
for kept in "${CLAUDE_CONFIG_DIR:-$HOME/.claude}"/projects/*/"$1".jsonl; do
  folder=$(grep -m1 -o '"cwd":"[^"]*"' "$kept" 2>/dev/null | cut -d'"' -f4)
  [ -n "$folder" ] && cd "$folder" 2>/dev/null && pwd && exit 0
done
exit 1
"""


class ClaudeCodeSessions:
    name: str = Harness.CLAUDE_CODE
    skills_dir = ClaudeHarness.skills_dir
    abilities: tuple[Ability, ...] = (Ability.LAUNCH, Ability.STOP, Ability.FREEZE, Ability.WATCH, Ability.PUSH)
    reports_open = True

    def __init__(
        self, environ: Mapping[str, str], transcripts: str | None = None, freezer: CgroupFreezer | None = None
    ) -> None:
        self._freezer = freezer or CgroupFreezer()
        if not self._freezer.supported():
            self.abilities = tuple(ability for ability in self.abilities if ability != Ability.FREEZE)
        self._listing = listing_of(environ)
        self._unlisted: set[str] = set()
        self.transcripts = Path(transcripts or claude_sessions.DEFAULT_TRANSCRIPTS).expanduser()
        self._launch = ClaudeHarness().launch
        self._written = claude_sessions.transcript_written(self.transcripts)

    def account_usage(self, account: Account, usage: Mapping[str, Windows]) -> AccountUsage:
        return claude_code_usage.account_usage(account, usage, time.time())

    def identity(self) -> ClaudeCodeListing:
        return self._listing

    def new_session(self, run: Callable[..., Any], cwd: Path) -> str:
        return str(uuid4())  # `claude --session-id` takes the id the caller mints

    def trust(self, env: Mapping[str, str], folder: Path) -> None:
        claude_code_trust.trust(env, folder)

    def login(self, run: Callable[..., Any], cwd: Path) -> str | None:
        command = ["claude", "auth", "status", "--json"]
        done = run(command, cwd=cwd, capture_output=True, text=True, check=False, timeout=60)
        try:
            said = json.loads(done.stdout)
            return f"{said['email']} {said['orgId']}" if said["loggedIn"] else None
        except ValueError, KeyError, TypeError:
            return ""

    def worktree_remove(self, session: str) -> list[str]:
        # It removes only a background session's worktree, and refuses one with uncommitted or unpushed work: never
        # pass the flags it offers to discard them
        return ["claude", "rm", session]

    def launch(
        self,
        task: str,
        verb: str,
        agent: tuple[str, str | None] | None,
        session: str,
        server: str,
        hold: Callable[[str], None] | None = None,
        worktree: str = "",
        text: str = "",
    ) -> list[str]:
        # The line comes through the inbox, from the session's own start hook: a prompt on the command reads as typed.
        *command, line = self._launch(task, verb, agent, session)
        line = f"{line}\n{text}" if text else line
        if hold:
            hold(line)
        own = ["--worktree", worktree] if worktree else []
        # `startup` alone: a `/clear`, a compaction or a resume would hand it the line again
        return [*command, *own, *self._reporting("startup", None if hold else [line], server)]

    def conversation(self, session: str, run: Callable[..., Any], cwd: Path) -> Path | None:
        done = run(
            ["sh", "-c", _FOLDER_OF, "sh", session], cwd=cwd, capture_output=True, text=True, check=False, timeout=60
        )
        return Path(done.stdout.strip()) if done.returncode == 0 else None

    def reopen(
        self,
        session: str,
        line: Path | None,
        server: str,
        prompt: str = "",
        agent: tuple[str, str | None] | None = None,
    ) -> list[str]:
        handed = ["--resumed", str(line)] if line else None
        typed = [prompt] if prompt else []
        reporting = self._reporting("resume", handed, server)
        return ["claude", "--resume", session, *model_flags(agent), *typed, *reporting]

    def _reporting(self, source: str, handed: list[str] | None, server: str) -> list[str]:
        """The flags that report a session to the StarPulse at `server` and give it its tools; a `SessionStart` of
        `source` runs `starpulse.cli.report.launch_line` with `handed`, when given. That start, each prompt and each turn end
        post the session's inbox."""
        hooks = []
        if handed is not None:
            say = shlex.join([sys.executable, "-I", "-m", "starpulse.cli.report.launch_line", *handed])
            hooks.append({"type": "command", "command": say, "timeout": 45})
        inbox = hook_rules.claude_code_inbox_hook(server)
        start = {"SessionStart": [{"matcher": source, "hooks": [*hooks, inbox]}]}
        return hook_rules.claude_code_flags(server, start, {}, [inbox])

    def last_message(self, session: str) -> dict[str, str]:
        return claude_sessions.last_message(self.transcripts, session)

    def last_turns(self, asked: Sequence[tuple[str, float]], now: float) -> list[str | None]:
        return claude_sessions.listed_turns(self.transcripts, [(session, now - since) for session, since in asked])

    def background_active_at(self, assignee: str) -> float | None:
        since = self.started(assignee)
        return None if since is None else claude_sessions.background_active_at(self.transcripts, assignee, since=since)

    def transcript_written(self, session: str) -> float | None:
        return self._written(session)

    def user_stopped_at(self, session: str) -> float | None:
        return claude_sessions.user_stopped_at(self.transcripts, session)

    def user_wrote_at(self, session: str, since: float) -> float | None:
        return claude_sessions.user_wrote_at(self.transcripts, session, since=since)

    def owner(self, session: str, accounts: Sequence[Account]) -> Account | None:
        # Claude Code stops a resume on any other account at a dialog that waits for its user
        if not (uuid := claude_sessions.owner_uuid(self.transcripts, session)):
            return None
        for account in accounts:  # by its own variables alone: a terminal does not take this process's
            if claude_code_trust.account_uuid(account.env) == uuid:
                return account
        raise StartFailedError("its conversation belongs to an account that is not listed or not signed in here")

    def local_id(self, session: str) -> str:
        """`session`, unless it is a URL, such as a Remote Control one, which names no session here; whether it runs is
        `runs`'s to say."""
        return "" if "://" in session else session

    def runs(self, session: str) -> bool:
        return self._listing.live(session)

    def processes(self, fresh: bool = False) -> Mapping[int, str] | None:
        rows = self._listing.rows(0.0 if fresh else None)
        return None if rows is None else {row.pid: row.session for row in rows}

    def named(self, session: str) -> str:
        row = self._listing.find(session, _NAMED_FOR_S)
        if row is None and session not in self._unlisted:  # opened since that listing; asked anew once
            self._unlisted.add(session)
            row = self._listing.find(session)
        return row.name if row else ""

    def running_session(self, holder: str) -> RunningSession | None:
        row = self._listing.find(holder)
        if row is None:
            return None
        return RunningSession(row.session, row.pid, row.cwd)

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
        if (listed := self.processes()) is None:
            raise OSError("Claude Code does not list its sessions, so no process of another is told apart")
        self._freezer.freeze(task, running.pid, set(listed))

    def thaw(self, task: str) -> None:
        self._freezer.thaw(task)

    def freeze_through(self, task: str, sessions: Sequence[str], route: Multiplexer) -> None:
        self._far(route, "freeze", task, "claude", *sessions)

    def thaw_through(self, task: str, route: Multiplexer) -> None:
        self._far(route, "thaw", task)

    def _far(self, route: Multiplexer, action: str, task: str, *arguments: str) -> None:
        """Run `cgroup_freeze` on the machine `route` reaches, so nothing of StarPulse need be installed there."""
        # its `python3` may predate `lazy import`
        source = Path(cgroup_freeze.__file__).read_text().replace("\nlazy import ", "\nimport ")
        command = ["python3", "-I", "-", *self._freezer.places, action, task, *arguments]
        try:
            with called_for(task, action):
                done = route.run(command, PurePosixPath("/"), stdin=source)
        except MultiplexerError as exc:
            raise OSError(str(exc)) from exc
        if done.exit_code:
            raise OSError(done.output.strip() or f"exit {done.exit_code}")

    def started(self, session: str) -> float | None:
        row = self._listing.find(session)
        return row.started if row else None

    def notifier(
        self,
        delivered: Callable[[str, Sequence[Line]], None],
        refresh: Callable[[Registration], bool] | None = None,
        *,
        reopen: Callable[[Registration, str], bool] | None = None,
        routes: SessionReach = THIS_MACHINE,
        agent: Callable[[str], tuple[str, str | None] | None] = lambda session: None,
    ) -> claude_code_notify.ClaudeCodeNotifier:
        return claude_code_notify.ClaudeCodeNotifier(
            post=claude_code_notify.post_inbox,
            resume=reopen or (lambda registration, prompt: False),
            runs=self.runs,
            now=time.monotonic,
            delivered=delivered,
            refresh=refresh,
            routes=routes,
        )

    def refresh_with(
        self,
        since: Callable[[], float | None],
        task_of: Callable[[str], str | None],
        restart: Callable[[str, str], bool] | None,
        listening: Callable[[str], bool],
    ) -> Callable[[Registration], bool] | None:
        return claude_code_notify.refresh_with(since, self.started, task_of, restart, listening) if restart else None
