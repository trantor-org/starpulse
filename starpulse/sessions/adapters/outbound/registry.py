"""Where a session is reached: one owner-only file per session, written when it subscribes.

The inbox socket and token are the harness's grant to the process that runs `board_subscribe`, so they are kept
here, in a `0600` file beside the config, and never in the session's JetStream consumer: the server would carry the
token, and a later change of the subscription would overwrite it.
"""

import json
import os
import threading
from dataclasses import asdict
from pathlib import Path

from starpulse.sessions.ports.notify import DIRECTORY, Registration

ROUTED = "routed"


def directory(base: Path, configured: str | None) -> Path:
    """The registry the server reads and a session's CLI writes: `[bridge] sessions_dir`, else beside the config."""
    return base / (configured or DIRECTORY)


class Registry:
    def __init__(self, directory: Path) -> None:
        self._directory = directory

    @property
    def directory(self) -> Path:
        return self._directory

    def put(self, key: str, registration: Registration) -> None:
        """Replace the registration of `key` (a session's consumer name) atomically, readable by its owner only."""
        self._directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        target = self._directory / f"{key}.json"
        scratch = target.with_suffix(f".{threading.get_ident()}.tmp")  # delivery puts from several threads
        descriptor = os.open(scratch, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, "w") as handle:
            kept = asdict(registration)
            # an earlier release reads no registration that names a field it lacks, and a terminal is the ordinary case
            if registration.entrypoint in ("", "cli"):
                del kept["entrypoint"]
            json.dump(kept, handle)
        scratch.replace(target)

    def get(self, key: str) -> Registration | None:
        try:
            return Registration(**json.loads((self._directory / f"{key}.json").read_text()))
        except OSError, ValueError, TypeError:
            return None

    def keys(self) -> list[str]:
        return sorted(file.stem for file in self._directory.glob("*.json"))

    def routed(self) -> Registry:
        """The copies delivery keeps of the registrations it routed, in a subdirectory `keys` never lists, so a
        running session's registration removed out of band is put back after a restart too."""
        return Registry(self._directory / ROUTED)

    def delete(self, key: str) -> None:
        (self._directory / f"{key}.json").unlink(missing_ok=True)
