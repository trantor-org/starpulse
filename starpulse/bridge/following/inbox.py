"""The inbox a session registers for delivery, and a line posted to it; the config is the caller's to read."""

import threading
from collections.abc import Callable, Mapping
from contextlib import closing, suppress
from pathlib import Path
from time import monotonic
from typing import Any

from starpulse.bridge.publishing.publisher import Publisher, Unavailable
from starpulse.bridge.subjects.naming import stream_subjects, token, wake_subject
from starpulse.sessions.adapters.outbound.registry import Registry, directory
from starpulse.sessions.ports.notify import Registration

# Only a caller that posts a line pays for them; a registration does not.
lazy from starpulse.event_log.sessions import claude_sessions
lazy from starpulse.sessions.adapters.outbound import claude_code_notify

#: How long a line waits for its session's running process to register its inbox.
_REGISTRATION_WAIT_S = 30.0
#: How long a registration's wake holds its hook, which runs on every prompt, once for each id a session is known by.
_WAKE_WAIT_S = 1.0


def _given(environ: Mapping[str, str]) -> tuple[str, str] | None:
    socket, secret = environ.get("CLAUDE_CODE_MESSAGING_SOCKET", ""), environ.get("CLAUDE_CODE_MESSAGING_TOKEN", "")
    return (socket, secret) if socket and secret else None


def registry_of(config: Path | None, configured: str | None) -> Registry:
    """The registrations beside the config at `config`, or in the `configured` directory."""
    return Registry(directory(config.parent if config else Path.cwd(), configured))


def register(
    session: str, environ: Mapping[str, str], config: Path | None, read_settings: Callable[[Path | None], Any]
) -> bool:
    """Record how to reach `session`, from the inbox the harness gave the process of `environ`, for the bridge's delivery;
    False when it gave none. `read_settings` reads the `[bridge]` of `config`, and its failure raises `ValueError`."""
    if (given := _given(environ)) is None:
        return False
    try:
        settings = read_settings(config)
    except (OSError, ValueError) as exc:
        raise ValueError(f"config: {exc}") from exc
    record(config, settings, session, *given, str(Path.cwd()))
    return True


def record(
    config: Path | None, settings: Any, session: str, socket: str, secret: str, cwd: str, turn_ended: bool = False
) -> None:
    """Keep the inbox of `session`, on `socket` behind the token `secret`, in the registry of `config` and its `[bridge]`
    `settings`, and tell delivery of the route. `turn_ended` says the hook that ends a turn posted it."""
    registration = Registration(session, socket, secret, cwd, turn_ended)
    registry_of(config, settings.sessions_dir).put(token(session), registration)
    _wake_delivery(settings)


def post_own(environ: Mapping[str, str], text: str) -> bool:
    """Post `text` to the inbox the harness gave the process of `environ`; False when it gave none or the socket refuses
    the line."""
    if (given := _given(environ)) is None:
        return False
    try:
        claude_code_notify.post_inbox(*given, claude_code_notify.attested(text))
    except OSError:
        return False
    return True


def post_line(session: str, text: str, records: Path, registry: Registry, settings: Any) -> bool:
    """Post `text` to the inbox `session` registered in `registry`, at the socket its process holds now by the harness's
    process records in `records`; False when no registration names that socket or the socket refuses the line."""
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
    return _awaited(settings, current, _REGISTRATION_WAIT_S)


def awaited_registration(settings: Any, registry: Registry, session: str, within_s: float) -> Registration | None:
    """The inbox `session` registers in `registry` within `within_s` seconds, None when it registers none."""
    return _awaited(settings, lambda: registry.get(token(session)), within_s)


def awaited_turn_end(settings: Any, registry: Registry, session: str, within_s: float) -> bool:
    """Whether `session` ends a turn within `within_s` seconds, by what its hooks post to `registry`."""

    def ended() -> Registration | None:
        held = registry.get(token(session))
        return held if held and held.turn_ended else None

    return _awaited(settings, ended, within_s) is not None


def _awaited(settings: Any, current: Callable[[], Registration | None], within_s: float) -> Registration | None:
    """What `current` reads once a registration's signal makes it read one, waiting `within_s` seconds at most."""
    registered = threading.Event()
    with suppress(Unavailable, OSError):
        link = Publisher(
            f"nats://127.0.0.1:{settings.port}", f"starpulse-{settings.board}", stream_subjects(settings.board)
        )
        with closing(link):
            link.listen(wake_subject(settings.board), registered.set)
            link.run(link.attach)
            give_up = monotonic() + within_s
            while not current() and registered.wait(give_up - monotonic()):
                registered.clear()
    return current()


def _wake_delivery(settings: Any) -> None:
    """Tell the bridge's delivery a route now exists, so events waiting on the session's consumer are handed over; a
    bridge that is off or not answering is started later with its first pass, which finds them."""
    try:
        link = Publisher(
            f"nats://127.0.0.1:{settings.port}", f"starpulse-{settings.board}", stream_subjects(settings.board)
        )
        with closing(link):
            link.signal(wake_subject(settings.board), within_s=_WAKE_WAIT_S)
    except Unavailable, OSError:
        pass
