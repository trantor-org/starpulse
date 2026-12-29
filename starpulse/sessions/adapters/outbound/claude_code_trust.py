"""Claude Code's settings of an account: who is signed in, and the folders it trusts, which it asks about before a new
session's first prompt."""

import contextlib
import json
import os
import shutil
import time
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from starpulse.contracts.events.adapter_records import StartFailedError

#: Age at which a lock was left by a process that died: Claude Code's own limit.
_LOCK_STALE_S = 10.0
#: How long the lock is waited for: a save holds it for far less.
_LOCK_WAIT_S = 10.0
_LOCK_PAUSE_S = 0.1


def _settings(env: Mapping[str, str]) -> Path:
    config = env.get("CLAUDE_CONFIG_DIR")
    return Path(config or env.get("HOME") or Path.home()) / ".claude.json"


def account_uuid(env: Mapping[str, str]) -> str:
    """The uuid of the account signed in where `env` selects; empty when its settings name none."""
    try:
        return str(json.loads(_settings(env).read_text())["oauthAccount"]["accountUuid"] or "")
    except OSError, ValueError, KeyError, TypeError:
        return ""


def _trusted(settings: Mapping[str, Any], folder: Path) -> bool:
    return bool(settings.get("projects", {}).get(str(folder), {}).get("hasTrustDialogAccepted"))


@contextmanager
def _locked(path: Path) -> Generator[None]:
    """Claude Code's own lock on `path`, a directory beside it, so a running session's save drops no entry."""
    lock = Path(f"{path}.lock")
    until = time.monotonic() + _LOCK_WAIT_S
    while True:
        try:
            lock.mkdir()
            break
        except FileExistsError:
            with contextlib.suppress(OSError):  # its holder let go, or another start took it over
                if time.time() - lock.stat().st_mtime > _LOCK_STALE_S:
                    lock.rmdir()
                    continue
        if time.monotonic() > until:
            raise TimeoutError(f"{lock} stayed held for {_LOCK_WAIT_S:.0f} s")
        time.sleep(_LOCK_PAUSE_S)
    try:
        yield
    finally:
        with contextlib.suppress(FileNotFoundError):
            lock.rmdir()


def trust(env: Mapping[str, str], folder: Path) -> None:
    """Mark `folder` trusted for the account `env` selects; `StartFailedError` when it cannot be. An account with no
    settings file yet is left alone, and a folder already trusted is read without the lock."""
    path = _settings(env).resolve()  # a linked file is replaced where it is, not its link
    folder = folder.resolve()  # as the session's own working directory reads
    try:
        # a save replaces the file whole, so a read needs no lock
        if not path.exists() or _trusted(json.loads(path.read_text()), folder):
            return
        with _locked(path):
            settings = json.loads(path.read_text())
            settings.setdefault("projects", {}).setdefault(str(folder), {})["hasTrustDialogAccepted"] = True
            partial = path.with_name(f"{path.name}.starpulse-{os.getpid()}")
            try:
                partial.touch(mode=0o600)
                shutil.copymode(path, partial)
                partial.write_text(json.dumps(settings, indent=2))
                partial.replace(path)
            finally:
                partial.unlink(missing_ok=True)
    except (OSError, ValueError, AttributeError, TypeError) as exc:  # the last two: not the shape Claude Code writes
        raise StartFailedError(f"{folder} could not be marked trusted in {path}: {exc}") from exc
