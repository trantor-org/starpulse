"""The account check `starpulse init` ends with: it reaches each account's machine, starts a throwaway session there the
way a Task's is started, sees it report in, wakes it, waits for its reply and closes it, and names the step that
failed."""

import socket
import time
import urllib.request
from collections.abc import Callable, Sequence
from contextlib import suppress
from http.client import HTTPException
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import urlsplit

from starpulse.bridge.following import inbox
from starpulse.bridge.subjects.naming import token
from starpulse.contracts.events.adapter_records import StartFailedError
from starpulse.contracts.requests import agent_key
from starpulse.contracts.sessions.signals import CLAUDE_CODE
from starpulse.contracts.values.store_values import Harness
from starpulse.event_log.database.location import agent_secret_path, database_url, project_folder, sqlite_file
from starpulse.runtime.config.loading import AccountFile, Config, load
from starpulse.runtime.sessions import reopen as session_reopen
from starpulse.sessions import hook_rules
from starpulse.sessions.adapters.outbound.account_routes import AccountRoutes
from starpulse.sessions.adapters.outbound.account_start import run_through
from starpulse.sessions.adapters.outbound.claude_code.notify import attested, post_inbox_through
from starpulse.sessions.adapters.outbound.registry import Registry
from starpulse.sessions.ports.harness import Account, SessionHarness
from starpulse.sessions.ports.multiplexer import Multiplexer, MultiplexerError, project_on

#: Seconds a throwaway session has to report in, or, where it sends no report, to be saved.
REPORT_WITHIN_S = 60.0
#: Seconds between two asks of whether it is saved.
_SAVED_ASK_S = 0.5
#: Seconds a woken session has to reply.
REPLY_WITHIN_S = 120.0
#: The `(model, effort)` a harness's throwaway session runs on, its own default where it names none.
_AGENTS = {CLAUDE_CODE: ("haiku", None)}
#: Seconds a `serve` that holds its port has to answer its first request.
_ANSWER_WITHIN_S = 60.0
#: What a harness that says it is signed out needs.
_SIGNED_OUT = {
    Harness.CLAUDE_CODE: "Claude Code is signed out on that machine: sign it in there with `claude auth login`",
    Harness.CURSOR: "Cursor is signed out on that machine: sign it in there with `cursor-agent login`",
    Harness.GROK: "Grok is signed out on that machine: sign it in there with `grok login`",
}
_NAME = "starpulse-check"
#: The throwaway session's line, which a harness with no inbox takes as its prompt, and the wake it is sent.
_VERB = "Reply with OK and do nothing else:"
_WAKE = "StarPulse account check. Reply with OK and do nothing else."
#: Seconds the account's machine has to say whether it has one of the programs an inbox needs.
_PROBE_WITHIN_S = 30.0
_INBOX_PROGRAM = "command -v python3 >/dev/null || command -v nc >/dev/null"


class _Failed(Exception):
    def __init__(self, step: str, reason: object) -> None:
        super().__init__(f"check failed at {step}: {reason}")


def check(settings: Path, accounts: Sequence[AccountFile]) -> list[str]:
    """Check each of `accounts`, those of the settings file `settings`, printing what passed; return each fault."""
    routed = [account for account in accounts if account.adapter]
    for account in accounts:
        if not account.adapter:
            print(f"{account.name}: not checked: it names no multiplexer, and the check starts its session through one")
    if not routed:
        return []
    config = load(settings)
    server = session_reopen.served(config)
    if not _listening(server):
        for account in routed:
            print(f"{account.name}: not checked: StarPulse is not running; start it, then run `starpulse init` again")
        return []
    # the throwaway session is launched with a key, signed with the running `serve`'s secret. Where its store holds
    # none, this is not that store, and a secret made here would sign a key `serve` refuses
    secret = agent_secret_path(sqlite_file(database_url(config.database_url, settings.parent)))
    if secret.exists():
        agent_key.keep_secret(secret)
    routes = session_reopen.account_routes(config)
    faults: list[str] = []
    logins: dict[tuple[str, str], list[Account]] = {}
    for account in (one for one in config.accounts if one.adapter):
        try:
            passed = _checked(config, settings, routes, server, account, logins)
        except* _Failed as failed:
            faults += [f"{account.name}: {one}" for one in failed.exceptions]
        else:
            print(f"{account.name}: check passed: {passed}")
    return faults + _double_counted(logins)


def _listening(server: str) -> bool:
    """Whether StarPulse runs at `server`, returning once it has answered: a `serve` still starting holds its port
    before it answers, and a session started then would find nothing at its address."""
    parts = urlsplit(server)
    port = parts.port or (443 if parts.scheme == "https" else 80)
    try:
        socket.create_connection((parts.hostname or "127.0.0.1", port), timeout=5).close()
    except OSError:
        return False
    asked = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with suppress(OSError, HTTPException):  # an address that never answers is named by the step that needs it
        asked.open(f"{server}/api/v1/health", timeout=_ANSWER_WITHIN_S).close()
    return True


def _checked(
    config: Config,
    settings: Path,
    routes: AccountRoutes,
    server: str,
    account: Account,
    logins: dict[tuple[str, str], list[Account]],
) -> str:
    """Take `account` through each step, filing it under its login once read; the steps that passed."""
    harness = config.session_harnesses()[account.harness]
    route = routes.of(account)
    assert route is not None  # only accounts that name an adapter are checked
    env = routes.env(account)
    cwd = project_on(route, project_folder(settings.parent))
    try:
        inbox_program = route.run(["sh", "-c", _INBOX_PROGRAM], PurePosixPath("/"), timeout=_PROBE_WITHIN_S)
        login = harness.login(run_through(route, env), Path("/"))
    except MultiplexerError as error:
        raise _Failed("reach", error) from error
    if login is None:
        raise _Failed("login", _SIGNED_OUT[Harness(account.harness)])
    if login:
        logins.setdefault((account.harness, login), []).append(account)
    else:
        print(f"{account.name}: its harness names no login, so it is not compared with the other accounts")
    lines: list[str] = []
    try:
        session = harness.new_session(run_through(route, env), cwd)
        name = f"{_NAME}-{session[:8]}"  # the launch names it too: of two names a harness takes, the last wins
        address = routes.reached(account, server)
        command = harness.launch(name, _VERB, _AGENTS.get(account.harness), session, address, lines.append)
    except (MultiplexerError, StartFailedError) as error:
        raise _Failed("start", error) from error
    # a harness that gives its line to `hold` takes messages at an inbox; one that does not is woken by being resumed
    if lines and inbox_program.exit_code:
        raise _Failed(
            "wake", "the machine has neither python3 nor nc, and writing into a session's inbox needs one of them"
        )
    opening = hook_rules.issued(account.harness, session, command, env)
    failed: _Failed | None = None
    try:
        _start(route, name, opening, PurePosixPath(cwd))
        if lines:
            _report_and_wake(config, settings, route, name, session, address)
        else:
            _reach(route, address)
            if harness.saved_after_launch:
                _await_saved(harness, run_through(route, env), session, cwd)
            route.close(name)
            # by its reopening command: a harness may refuse to launch a second session under one id
            resume = harness.reopen(session, address, _WAKE, _AGENTS.get(account.harness))
            if resume is None:
                raise _Failed("wake", "its harness reopens no session")
            reopened = hook_rules.issued(account.harness, session, resume, env)
            _start(route, name, reopened, PurePosixPath(cwd), step="wake")
    except _Failed as error:
        failed = error
    except MultiplexerError as error:
        failed = _Failed("wake", error)
    finally:
        closed = _close(config, settings, route, name, session)
    if failures := [one for one in (failed, closed) if one]:
        raise ExceptionGroup(name, failures)
    if lines:
        return "reached, started, reported in, woken, replied, closed"
    return "reached, started, woken, closed; its harness sends no report of its own, so none was awaited"


def _start(route: Multiplexer, name: str, command: list[str], cwd: PurePosixPath, step: str = "start") -> None:
    try:
        route.start(name, command, cwd)
        if not route.running(name):
            raise _Failed(step, "the session exited as soon as it started")
    except MultiplexerError as error:
        raise _Failed(step, error) from error


def _reach(route: Multiplexer, address: str) -> None:
    """Ask StarPulse's health at `address` from the account's machine, which a session that reports nothing posts to."""
    url = f"{address}/api/v1/health"
    command = ["curl", "-sS", "-o", "/dev/null", "-w", "%{http_code}", "--noproxy", "*", "-m", "10", url]
    try:
        asked = route.run(command, PurePosixPath("/"))
    except MultiplexerError as error:
        raise _Failed("report in", f"the machine could not ask {address}: {error}") from error
    if asked.output.strip() not in ("200", "503"):  # 503 is StarPulse too, naming a component not ready
        raise _Failed("report in", f"the machine does not reach StarPulse at {address}: {asked.output.strip()}")


def _await_saved(harness: SessionHarness, run: Callable[..., Any], session: str, cwd: Path) -> None:
    """Wait for the account's machine to have saved `session`: closed before that, there is nothing to reopen."""
    give_up = time.monotonic() + REPORT_WITHIN_S
    while harness.conversation(session, run, cwd) is None:
        if time.monotonic() >= give_up:
            raise _Failed(
                "wake",
                f"the session saved nothing to reopen within {REPORT_WITHIN_S:.0f} s: check that no question waits on "
                "its screen",
            )
        time.sleep(_SAVED_ASK_S)  # adr-exempt: handshake


def _registry(config: Config, settings: Path) -> Registry:
    return inbox.registry_of(settings, config.bridge.sessions_dir)


def _report_and_wake(config: Config, settings: Path, route: Multiplexer, name: str, session: str, address: str) -> None:
    registry = _registry(config, settings)
    reported = inbox.awaited_registration(config.bridge, registry, session, REPORT_WITHIN_S)
    if reported is None:
        try:
            state = "still runs" if route.running(name) else "has exited"
        except MultiplexerError as error:
            state = f"could not be asked after ({error})"
        raise _Failed(
            "report in",
            f"the session {state} and posted nothing to {address} within {REPORT_WITHIN_S:.0f} s: check that its "
            "machine reaches that address and has `curl`, and that no question waits on its screen",
        )
    try:
        post_inbox_through(route, reported.socket, reported.token, attested(_WAKE))
    except (MultiplexerError, OSError) as error:
        raise _Failed("wake", error) from error
    if not inbox.awaited_turn_end(config.bridge, registry, session, REPLY_WITHIN_S):
        raise _Failed(
            "wake",
            f"the session took the message and sent no reply within {REPLY_WITHIN_S:.0f} s: check that the account "
            "can use Haiku and has usage left",
        )


def _close(config: Config, settings: Path, route: Multiplexer, name: str, session: str) -> _Failed | None:
    """End the throwaway session and forget its inbox; what failed, else None."""
    try:
        route.close(name)
    except MultiplexerError as error:
        return _Failed("close", f"{error}; close {name} on that machine yourself")
    finally:
        registry = _registry(config, settings)
        registry.delete(token(session))
        registry.routed().delete(token(session))
    return None


def _double_counted(logins: dict[tuple[str, str], list[Account]]) -> list[str]:
    """Each set of accounts with one login whose usage is kept apart, so each counts as room of its own."""
    return [
        f"{' and '.join(account.name for account in same)}: one login and no shared usage meter, so its room is "
        "counted twice: give each the same `usage_meter`"
        for same in logins.values()
        if len({account.meter for account in same}) > 1
    ]
