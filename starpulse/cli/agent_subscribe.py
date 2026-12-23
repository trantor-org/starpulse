"""`board_subscribe` and `board_unsubscribe`: ask the bridge to add a subject to, or remove it from, the calling session's
JetStream consumer."""

import argparse
import threading
from collections.abc import Mapping
from contextlib import closing, suppress
from pathlib import Path
from time import monotonic
from typing import Any

from starpulse.bridge.publisher import Publisher, Unavailable
from starpulse.bridge.requests import ask, ask_default
from starpulse.bridge.subjects import stream_subjects, task_subject, token, wake_subject
from starpulse.bridge.subscriptions import covers, explicit_subject
from starpulse.cli import agent_wire
from starpulse.cli.agent_wire import CliError
from starpulse.runtime.config_file import bridge_settings, discover
from starpulse.sessions.adapters.outbound.registry import Registry, directory
from starpulse.sessions.ports.notify import Registration

# Only a caller that reads the whole config or a consumer pays for them; a registration does neither.
lazy from starpulse.bridge.consumers import Consumers
lazy from starpulse.event_log import claude_sessions
lazy from starpulse.runtime.config import ConfigError, load
lazy from starpulse.sessions.adapters.outbound import claude_code_notify

#: How long a line waits for its session's running process to register its inbox.
_REGISTRATION_WAIT_S = 30.0

__all__ = ["register", "subscribed"]


def bridge(args: argparse.Namespace) -> Any:
    """The config's `[bridge]`, refused when the config is unreadable."""
    try:
        config = load(discover(args.config), adapters=False)
    except (ConfigError, OSError, ValueError) as exc:
        raise CliError("refused", f"config: {exc}") from exc
    return config.bridge


def _target(args: argparse.Namespace, environ: Mapping[str, str]) -> tuple[Any, str, list[str]]:
    config = bridge(args)
    session = args.session or environ.get("STARPULSE_SESSION", "")
    if not session:
        raise CliError("usage", "no session; pass `--session` or set `STARPULSE_SESSION`")
    try:
        subjects = [explicit_subject(config.board, subject) for subject in args.subject]
    except ValueError as exc:
        raise CliError("refused", str(exc)) from exc
    return config, token(session), subjects


def _registry(config: Path | None, configured: str | None) -> Registry:
    return Registry(directory(config.parent if config else Path.cwd(), configured))


def routed(session: str, config: Path | None = None) -> bool:
    """Whether the bridge's delivery has a route to `session`: a registration under its consumer name, or under the local
    session a claude.ai URL names; without one its events wait on the consumer and no turn starts."""
    found = discover(config)
    try:
        settings = load(found, adapters=False)
        registry = _registry(found, settings.bridge.sessions_dir if found else None)
        local = settings.session_harness().local_id(session)
    except ConfigError, OSError, ValueError:
        return False
    return any(registry.get(token(name)) for name in filter(None, {session, local}))


def post_line(session: str, text: str, records: Path, config: Path | None = None) -> bool:
    """Post `text` to the inbox `session` registered for delivery, at the socket its process holds now by the harness's
    process records in `records`; False when no registration names that socket, the config is unreadable, or the socket
    refuses the line."""
    found = discover(config)
    try:
        settings = bridge_settings(found)
    except OSError, ValueError:
        return False
    registry = _registry(found, settings.sessions_dir if found else None)
    registration = _current_registration(settings, registry, session, records)
    if registration is None:
        return False
    try:
        claude_code_notify.post_inbox(registration.socket, registration.token, claude_code_notify.attested(text))
    except OSError:
        return False
    return True


def _current_registration(settings: Any, registry: Registry, session: str, records: Path) -> Registration | None:
    socket = claude_sessions.live_socket(records)(session)

    def current() -> Registration | None:
        held = registry.get(token(session))
        return held if held and socket in (None, held.socket) else None

    if socket is None or current():
        return current()
    # A process just launched is in the records before its hook registers it: the registry holds an earlier process's
    # token, or none, until the registration that signals the wake.
    registered = threading.Event()
    with suppress(Unavailable, OSError):
        link = Publisher(
            f"nats://127.0.0.1:{settings.port}", f"starpulse-{settings.board}", stream_subjects(settings.board)
        )
        with closing(link):
            link.listen(wake_subject(settings.board), registered.set)
            link.run(link.attach)
            give_up = monotonic() + _REGISTRATION_WAIT_S
            while not current() and registered.wait(give_up - monotonic()):
                registered.clear()
    return current()


def _register(args: argparse.Namespace, environ: Mapping[str, str]) -> bool:
    """Record how to reach the calling session, from the inbox the harness gave its process, for the bridge's delivery."""
    socket, secret = environ.get("CLAUDE_CODE_MESSAGING_SOCKET", ""), environ.get("CLAUDE_CODE_MESSAGING_TOKEN", "")
    if not (socket and secret):
        return False
    own = environ.get("STARPULSE_SESSION", "")
    session = args.session or own
    if session != own:
        return False
    found = discover(args.config)
    try:
        settings = bridge_settings(found)
    except (OSError, ValueError) as exc:
        raise CliError("refused", f"config: {exc}") from exc
    _registry(found, settings.sessions_dir if found else None).put(
        token(session), Registration(session, socket, secret, str(Path.cwd()))
    )
    _subscribe_to_incidents(settings, token(session))
    _wake_delivery(settings)
    return True


def _subscribe_to_incidents(settings: Any, session: str) -> None:
    """Subscribe the session to incident topics before any opens, since an incident is published once and a consumer made
    later never receives it; a bridge that is off or not answering leaves the next registration to do it."""
    with suppress(Unavailable, ValueError):
        ask_default(f"nats://127.0.0.1:{settings.port}", settings.board, session)


def _wake_delivery(settings: Any) -> None:
    """Tell the bridge's delivery a route now exists, so events waiting on the session's consumer are handed over; a
    bridge that is off or not answering is started later with its first pass, which finds them."""
    try:
        link = Publisher(
            f"nats://127.0.0.1:{settings.port}", f"starpulse-{settings.board}", stream_subjects(settings.board)
        )
        with closing(link):
            link.signal(wake_subject(settings.board))
    except Unavailable, OSError:
        pass


def _change(args: argparse.Namespace, environ: Mapping[str, str], add: bool) -> dict[str, Any]:
    """Ask the bridge to make the change, so it alone writes the consumer and no grant of its own races this one."""
    config, session, subjects = _target(args, environ)
    try:
        answer = ask(f"nats://127.0.0.1:{config.port}", config.board, session, subjects, add)
    except Unavailable as exc:
        raise CliError("unavailable", f"the bridge did not answer: {exc}") from exc
    except ValueError as exc:
        raise CliError("refused", str(exc)) from exc
    return {"session": session, "subject": subjects, "changed": answer["changed"], "subjects": answer["subjects"]}


def subscribe(args: argparse.Namespace, environ: Mapping[str, str]) -> dict[str, Any]:
    changed = _change(args, environ, add=True)
    _register(args, environ)
    return changed


def unsubscribe(args: argparse.Namespace, environ: Mapping[str, str]) -> dict[str, Any]:
    return _change(args, environ, add=False)


def register(args: argparse.Namespace, environ: Mapping[str, str]) -> dict[str, Any]:
    """Record the calling session's inbox with no subject, so its claim subscriptions reach it (a resumed session
    has a new socket and token); `registered` is false for a process the harness gave no inbox, or a session not its own."""
    session = args.session or environ.get("STARPULSE_SESSION", "")
    if not session:
        raise CliError("usage", "no session; pass `--session` or set `STARPULSE_SESSION`")
    return {"session": session, "registered": _register(args, environ)}


def subscribed(session: str, task: str, event: str, uuid: str, config: Path | None = None) -> bool:
    """Whether the consumer of `session`, or of the local session a claude.ai URL names, filters `event` of the task the
    key `task` names, on the subject the bridge publishes it on: under `uuid`, the `uuid` `board_task` reads (its
    `id` is the key), else the key. False when the bridge is off or unreachable."""
    try:
        settings = bridge(argparse.Namespace(config=config))
        stream = f"starpulse-{settings.board}"
        link = Publisher(f"nats://127.0.0.1:{settings.port}", stream, stream_subjects(settings.board))
        with closing(link):
            consumers = Consumers(link, stream)
            names = filter(None, {session, agent_wire.session_harness(config).local_id(session)})
            filters = [held for name in names for held in consumers.get(token(name)).filters]
    except CliError, Unavailable, OSError:
        return False
    subject = task_subject(settings.board, uuid or task, event)
    return bool(subject) and any(covers(held, subject) for held in filters)
