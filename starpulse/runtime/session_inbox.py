"""How the bridge reaches a session, over the config this process discovers: register its inbox, or post it a line."""

from collections.abc import Mapping
from pathlib import Path

from starpulse.bridge.following import inbox
from starpulse.bridge.subjects.naming import token
from starpulse.runtime.config_file import bridge_settings, discover

# Only a caller that reads the whole config pays for it; a registration does not.
lazy from starpulse.runtime.config import ConfigError, load

__all__ = ["post_line", "register"]


def routed(session: str, config: Path | None = None) -> bool:
    """Whether the bridge's delivery has a route to `session`: a registration under its consumer name, or under the local
    session a claude.ai URL names; without one its events wait on the consumer and no turn starts."""
    try:
        found = discover(config)
        settings = load(found, adapters=False)
        registry = inbox.registry_of(found, settings.bridge.sessions_dir if found else None)
        local = settings.session_harness().local_id(session)
    except ConfigError, OSError, ValueError:
        return False
    return any(registry.get(token(name)) for name in filter(None, {session, local}))


def post_line(session: str, text: str, records: Path, config: Path | None = None) -> bool:
    """Post `text` to the inbox `session` registered for delivery, at the socket its process holds now by the harness's
    process records in `records`; False when no registration names that socket, the config is unreadable, or the socket
    refuses the line."""
    try:
        found = discover(config)
        settings = bridge_settings(found)
    except OSError, ValueError:
        return False
    registry = inbox.registry_of(found, settings.sessions_dir if found else None)
    return inbox.post_line(session, text, records, registry, settings)


def register(session: str, environ: Mapping[str, str], config: Path | None = None) -> bool:
    """Record how to reach `session`, from the inbox the harness gave the process of `environ`, for the bridge's delivery;
    False when it gave none. Raises `ValueError` when the config is unreadable."""
    return inbox.register(session, environ, discover(config), bridge_settings)
