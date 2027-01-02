"""Claude Code as the configured harness: its listing of what runs, its transcripts, inboxes and launch command."""

import json
import logging
import math
import threading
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
from starpulse.sessions.adapters.outbound.claude_code import models as claude_code_models
from starpulse.sessions.adapters.outbound.claude_code import notify as claude_code_notify
from starpulse.sessions.adapters.outbound.claude_code import trust as claude_code_trust
from starpulse.sessions.adapters.outbound.claude_code import usage as claude_code_usage
from starpulse.sessions.adapters.outbound.claude_code.listing import ClaudeCodeListing, listing_of, listing_through
from starpulse.sessions.adapters.outbound.transcript_records import (
    account_settings_through,
    background_active_through,
    owner_through,
    session_records_through,
    tail_through,
    user_wrote_through,
    written_through,
)
from starpulse.sessions.adapters.outbound.written_reads import WrittenReads
from starpulse.sessions.ports.harness import (
    NO_MACHINE,
    Ability,
    Account,
    AccountUsage,
    DetectedModel,
    Reach,
    RunningSession,
    Windows,
    runs_on_machine,
)
from starpulse.sessions.ports.multiplexer import NO_REACH, Multiplexer, MultiplexerError, SessionReach, called_for
from starpulse.sessions.ports.notify import Line, Registration
from starpulse.sessions.ports.session import SessionRefused

#: How old a listing may be and still name a session, seconds: each telemetry export of an unbound session asks.
_NAMED_FOR_S = 60.0
#: Seconds a stopped session's process is given to exit.
_STOP_TIMEOUT_S = 30.0
#: Seconds a last message read through an account's adapter is kept within one turn.
_KEPT_S = 30.0
logger = logging.getLogger(__name__)
#: Prints the folder the conversation `$1` began in, the only one Claude Code resumes it from; fails when its transcript
#: or that folder is gone.
_FOLDER_OF = """
for kept in "${CLAUDE_CONFIG_DIR:-$HOME/.claude}"/projects/*/"$1".jsonl; do
  folder=$(grep -m1 -o '"cwd":"[^"]*"' "$kept" 2>/dev/null | cut -d'"' -f4)
  [ -n "$folder" ] && cd "$folder" 2>/dev/null && pwd && exit 0
done
exit 1
"""
#: Prints the folder Claude Code puts the worktrees of the repository here under: its main checkout's root, also from a
#: linked worktree, or the bare repository a linked worktree belongs to; fails outside a repository and in a bare
#: repository itself, where Claude Code makes no worktree.
_WORKTREES_ROOT = """
own=$(git rev-parse --path-format=absolute --git-dir 2>/dev/null) || exit 1
common=$(git rev-parse --path-format=absolute --git-common-dir 2>/dev/null) || exit 1
[ "$own" = "$common" ] && exec git rev-parse --show-toplevel 2>/dev/null
printf '%s\\n' "${common%/.git}"
"""


class ClaudeCodeSessions:
    name: str = Harness.CLAUDE_CODE
    skills_dir = ClaudeHarness.skills_dir
    abilities: tuple[Ability, ...] = (Ability.LAUNCH, Ability.STOP, Ability.FREEZE, Ability.WATCH, Ability.PUSH)
    reports_open = True
    has_inbox = True
    saved_after_launch = False
    #: Its line goes into the inbox, which drops one whose JSON frame passes 1 MiB, and that JSON writes a byte as up to
    #: six.
    start_message_limit = 150_000

    def __init__(
        self, environ: Mapping[str, str], transcripts: str | None = None, freezer: CgroupFreezer | None = None
    ) -> None:
        self._freezer = freezer or CgroupFreezer()
        self._listing = listing_of(environ)
        self._unlisted: set[str] = set()
        #: Each far session's last message: the turn and time it was read at.
        self._said: dict[str, tuple[str, float, dict[str, str]]] = {}
        #: The sessions and turns a thread reads the message of now.
        self._reading: set[tuple[str, str]] = set()
        self.transcripts = Path(transcripts or claude_sessions.DEFAULT_TRANSCRIPTS).expanduser()
        self._launch = ClaudeHarness().launch
        self._written = WrittenReads(written_through)

    def account_usage(self, account: Account, usage: Mapping[str, Windows], model: str | None = None) -> AccountUsage:
        return claude_code_usage.account_usage(account, usage, time.time())  # its windows cover every model

    def identity(self) -> ClaudeCodeListing:
        return self._listing

    def new_session(self, run: Callable[..., Any], cwd: Path) -> str:
        return str(uuid4())  # `claude --session-id` takes the id the caller mints

    def models(self, run: Callable[..., Any], cwd: Path) -> Sequence[DetectedModel]:
        command = list(claude_code_models.COMMAND)
        done = run(command, cwd=cwd, capture_output=True, text=True, check=False, timeout=60)
        return claude_code_models.listed(done)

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

    def worktree_folder(self, folder: Path, worktree: str, run: Callable[..., Any]) -> Path | None:
        done = run(["sh", "-c", _WORKTREES_ROOT], cwd=folder, capture_output=True, text=True, check=False, timeout=60)
        return Path(done.stdout.strip()) / ".claude" / "worktrees" / worktree if done.returncode == 0 else None

    def launch(
        self,
        task: str,
        verb: str,
        agent: tuple[str, str | None] | None,
        session: str,
        server: str,
        hold: Callable[[str], None],
        worktree: str = "",
        text: str = "",
        quiet: bool = False,
    ) -> list[str]:
        # The line comes through the inbox, once the session's start hook posts it: a prompt on the command reads as typed.
        *command, line = self._launch(task, verb, agent, session)
        if not quiet:
            hold(f"{line}\n{text}" if text else line)
        own = ["--worktree", worktree] if worktree else []
        return [*command, *own, *self._reporting("startup", server)]

    def conversation(self, session: str, run: Callable[..., Any], cwd: Path) -> Path | None:
        done = run(
            ["sh", "-c", _FOLDER_OF, "sh", session], cwd=cwd, capture_output=True, text=True, check=False, timeout=60
        )
        return Path(done.stdout.strip()) if done.returncode == 0 else None

    def reopen(
        self,
        session: str,
        server: str,
        prompt: str = "",
        agent: tuple[str, str | None] | None = None,
    ) -> list[str]:
        typed = [prompt] if prompt else []
        reporting = self._reporting("resume", server)
        return ["claude", "--resume", session, *model_flags(agent), *typed, *reporting]

    def _reporting(self, source: str, server: str) -> list[str]:
        """The flags that report a session to the StarPulse at `server` and give it its tools; a `SessionStart` of
        `source`, each prompt and each turn end post the session's inbox."""
        inbox = hook_rules.claude_code_inbox_hook(server)
        start = {"SessionStart": [{"matcher": source, "hooks": [inbox]}]}
        return hook_rules.claude_code_flags(server, start, {}, [inbox])

    def command_prompt(self, command: Sequence[str]) -> str:
        return ""  # its transcript says who typed each prompt

    def last_message(
        self, session: str, reach: Reach = NO_MACHINE, turn: str = "", redraw: Callable[[], object] = lambda: None
    ) -> dict[str, str]:
        if machine := reach(session):
            return dict(self._far_message(session, *machine, turn, redraw))
        return claude_sessions.last_message(self.transcripts, session)

    def _far_message(
        self, session: str, account: Account, route: Multiplexer, turn: str, redraw: Callable[[], object]
    ) -> dict[str, str]:
        """The message last read of `session`, none before its first read. A card is drawn often and never waits on a
        machine: one read for another `turn`, or `_KEPT_S` ago, is read again on a thread."""
        read_for, read_at, said = self._said.get(session) or ("", -math.inf, {})
        stale = read_for != turn or time.monotonic() - read_at >= _KEPT_S
        if stale and (session, turn) not in self._reading:
            self._reading.add((session, turn))
            args = (session, account, route, turn, redraw)
            threading.Thread(target=self._read_message, args=args, name="last-message", daemon=True).start()
        return said

    def _read_message(
        self, session: str, account: Account, route: Multiplexer, turn: str, redraw: Callable[[], object]
    ) -> None:
        """Keep the message `route` reads, none where the machine cannot be read, and `redraw` when it differs."""
        try:
            try:
                lines = tail_through(route, account.env, session, claude_sessions.TAIL_BYTES)
                said = claude_sessions.report_of(lines)
            except MultiplexerError as error:
                logger.warning("cannot read the last message of session %s: %s", session, error)
                said = {}
            _, _, before = self._said.get(session) or ("", 0.0, {})
            self._said[session] = (turn, time.monotonic(), said)
        finally:
            self._reading.discard((session, turn))
        if said != before:
            redraw()

    def last_turns(self, asked: Sequence[tuple[str, float]], now: float) -> list[str | None]:
        return claude_sessions.listed_turns(self.transcripts, [(session, now - since) for session, since in asked])

    def background_active_at(self, assignee: str, reach: Reach = NO_MACHINE) -> float | None:
        if machine := reach(assignee):
            account, route = machine
            try:
                return background_active_through(route, account.env, assignee)
            except MultiplexerError as error:
                logger.warning("cannot read the background commands of session %s: %s", assignee, error)
                return None
        since = self.started(assignee)
        return None if since is None else claude_sessions.background_active_at(self.transcripts, assignee, since=since)

    def helper_over(self, session: str, helper: str, since: float, reach: Reach = NO_MACHINE) -> bool:
        return True  # its `Stop` input lists what still runs, so no helper of it is kept

    def transcript_written(self, session: str, reach: Reach = NO_MACHINE, since: float | None = None) -> float | None:
        return self._written(session, reach, since)

    def turn_over(self, session: str, reach: Reach = NO_MACHINE) -> None:
        return None  # it takes messages in its inbox, mid-turn too

    def user_stopped_through(
        self, session: str, route: Multiplexer, env: Mapping[str, str], *, spare_jobs: bool = False
    ) -> float | None:
        records = session_records_through(route, env, session) or []
        if spare_jobs and claude_sessions.backgrounds(records, since=claude_sessions.process_started(records)):
            return None
        return claude_sessions.stopped_at(reversed(records))

    def user_wrote_at(self, session: str, since: float) -> float | None:
        return claude_sessions.user_wrote_at(self.transcripts, session, since=since)

    def user_wrote_through(
        self, session: str, route: Multiplexer, env: Mapping[str, str], *, since: float
    ) -> float | None:
        return user_wrote_through(route, env, session, since=since)

    def owner(
        self, session: str, accounts: Sequence[Account], route_of: Callable[[Account], Multiplexer | None]
    ) -> Account | None:
        # Claude Code stops a resume on any other account at a dialog that waits for its user
        reached = [(account, route) for account in accounts if (route := route_of(account))]
        said: list[tuple[int, str]] = []
        unread: MultiplexerError | None = None
        for account, route in reached:
            try:
                if found := owner_through(route, account.env, session):
                    said.append(found)
            except MultiplexerError as error:
                unread = error
        if said:
            uuid = min(said)[1]  # of the copy written last
            for account, route in reached:
                try:
                    if claude_code_trust.account_uuid(account_settings_through(route, account.env)) == uuid:
                        return account
                except MultiplexerError as error:
                    unread = error
        if unread:  # an account that could not be read may be the owner
            raise unread
        if said:
            raise StartFailedError("its conversation belongs to an account that is not listed or not signed in")
        return None

    def local_id(self, session: str) -> str:
        """`session`, unless it is a URL, such as a Remote Control one, which names no session here; whether it runs is
        `runs`'s to say."""
        return "" if "://" in session else session

    def runs(self, session: str) -> bool:
        return self._listing.live(session)

    def processes(self, fresh: bool = False) -> Mapping[int, str] | None:
        rows = self._listing.rows(0.0 if fresh else None)
        return None if rows is None else {row.pid: row.session for row in rows}

    def listed_through(self, route: Multiplexer, env: Mapping[str, str]) -> Mapping[int, str] | None:
        rows = listing_through(route, env.get("CLAUDE_CONFIG_DIR", "")).rows(0.0)  # ty: ignore[invalid-argument-type]  # a route is hashable
        return None if rows is None else {row.pid: row.session for row in rows}

    def runs_through(self, session: str, route: Multiplexer, env: Mapping[str, str]) -> bool:
        return listing_through(route, env.get("CLAUDE_CONFIG_DIR", "")).live(session)  # ty: ignore[invalid-argument-type]  # a route is hashable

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
        routes: SessionReach = NO_REACH,
        agent: Callable[[str], tuple[str, str | None] | None] = lambda session: None,
        reach: Reach = NO_MACHINE,
    ) -> claude_code_notify.ClaudeCodeNotifier:
        return claude_code_notify.ClaudeCodeNotifier(
            resume=reopen or (lambda registration, prompt: False),
            runs=lambda session: self.runs(session) or runs_on_machine(self, session, reach),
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
