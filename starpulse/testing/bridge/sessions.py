"""A session the client registered for the bridge's delivery, as the bridge reads it back."""

from pathlib import Path

from starpulse.bridge.subjects.naming import token
from starpulse.sessions.adapters.outbound.registry import Registry, directory

__all__ = ["registered_socket"]


def registered_socket(base: Path, sessions_dir: str, session: str) -> str | None:
    """The inbox socket the registry in `base/sessions_dir` holds for `session`, or None when it holds none."""
    held = Registry(directory(base, sessions_dir)).get(token(session))
    return held.socket if held else None
