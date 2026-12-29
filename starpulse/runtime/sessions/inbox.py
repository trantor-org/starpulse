"""How the bridge reaches a session, over the config this process discovers: register its inbox, or post it a line."""

from collections.abc import Mapping
from pathlib import Path

from starpulse.bridge.following import inbox
from starpulse.bridge.subjects.naming import token
from starpulse.runtime.config.file import bridge_settings, discover

__all__ = ["post_line", "register"]


def routed(session: str, config: Path | None = None) -> bool:
    """Whether the bridge's delivery has a route to `session`: a registration under its consumer name; without one its
    events wait on the consumer and no turn starts."""
    try:
        found = discover(config)
        settings = bridge_settings(found)
    except OSError, ValueError:
        return False
    return inbox.registry_of(found, settings.sessions_dir).get(token(session)) is not None


def post_line(session: str, text: str, config: Path | None = None) -> bool:
    """Post `text` to the inbox `session` registered for delivery; False when it registered none, the config is
    unreadable, or the socket refuses the line."""
    try:
        found = discover(config)
        settings = bridge_settings(found)
    except OSError, ValueError:
        return False
    registry = inbox.registry_of(found, settings.sessions_dir)
    return inbox.post_line(session, text, registry)


def register(session: str, environ: Mapping[str, str], config: Path | None = None) -> bool:
    """Record how to reach `session`, from the inbox the harness gave the process of `environ`, for the bridge's delivery;
    False when it gave none. Raises `ValueError` when the config is unreadable."""
    return inbox.register(session, environ, discover(config), bridge_settings)
