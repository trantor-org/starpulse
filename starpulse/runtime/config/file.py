"""Finding the config file and reading `[bridge]` from it alone, which loads none of the config model."""

import os
import shlex
import tomllib
from pathlib import Path, PurePath

from starpulse.event_log.database.location import PROJECT_DIRECTORY
from starpulse.runtime.nats_server.server import DEFAULT_BOARD, DEFAULT_PORT, Bridge

#: Where a project keeps its settings file, from its folder.
SETTINGS = Path(PROJECT_DIRECTORY) / "starpulse.toml"
#: Where the release before kept it, looked for only to refuse it.
_ROOT_FILE = "starpulse.toml"
#: What each variable that sets a setting starts with.
PREFIX = "STARPULSE_CONFIG_"


class SettingsMovedError(ValueError):
    """A project whose settings file is at the root, where no lookup reads it."""


def moved_settings(root: PurePath) -> SettingsMovedError:
    """The refusal of the settings file left at `root`, the project folder's absolute path."""
    folder, linked = (shlex.quote(str(root / name)) for name in (PROJECT_DIRECTORY, SETTINGS))
    link = f"mkdir -p {folder} && ln -s ../{_ROOT_FILE} {linked}"
    return SettingsMovedError(
        f"{root / _ROOT_FILE} is not read: StarPulse reads {SETTINGS} now. In a branch cut before the project "
        "moved the file, rebase onto the branch that has it. Otherwise move it there and rewrite its relative "
        f"paths, which are read from the file's own folder, or leave it where it is and link it: `{link}`"
    )


def settings_file(directory: Path) -> Path | None:
    """`directory`'s settings file, a link resolved to its target so the files it names are read from beside the
    target, or None when it has none. Raises `SettingsMovedError` for one left at the root."""
    path = directory / SETTINGS
    if path.is_file():
        return path.resolve()
    if (directory / _ROOT_FILE).is_file():
        raise moved_settings(directory.absolute())
    return None


def settings_path(directory: Path) -> Path:
    """`directory`'s settings file as `settings_file` reads it; loading it fails when the directory has none."""
    return settings_file(directory) or directory / SETTINGS


def discover(path: Path | None) -> Path | None:
    """`path`, else the working directory's settings file, else None (the defaults). A link named in a `.starpulse/`
    is resolved, so naming the file there reads the paths in it as finding it does."""
    if path is None:
        return settings_file(Path())
    return path.resolve() if path.parent.name == PROJECT_DIRECTORY else path


def linked_folder(named: Path | None) -> Path:
    """The folder of the settings file `named`, or the working directory's, links to. Only the file's own links are
    followed, so the path keeps each folder link above it that `named` spells, and a later use follows one that moved.
    The working directory a relative path starts from has its links resolved already."""
    path = (named or SETTINGS).absolute()
    while path.is_symlink():
        path = path.parent / path.readlink()
    return path.parent


def variable(*path: str) -> str:
    """The environment variable of the setting at `path`, its tables then its key."""
    return PREFIX + "_".join(path).upper()


def from_environment(*path: str) -> str | None:
    """What the variable of the setting at `path` says; None when it is unset or empty, which leaves the file to say."""
    return os.environ.get(variable(*path)) or None


def bridge_settings(path: Path | None) -> Bridge:
    """The `port`, `board` and `sessions_dir` of `[bridge]`, each from its variable, else `path`, else its default. The
    rest of the file is not validated, which a caller on a hot path (a session's turn end) accepts for the time the config model costs.
    Raises `OSError` or `ValueError` when the file cannot be read or parsed."""
    table = tomllib.loads(path.read_text()).get("bridge", {}) if path else {}
    if not isinstance(table, dict):
        raise ValueError(f"{path}: bridge is not a table")
    port = from_environment("bridge", "port")
    return Bridge(
        port=int(port) if port else table.get("port", DEFAULT_PORT),
        board=from_environment("bridge", "board") or table.get("board", DEFAULT_BOARD),
        sessions_dir=from_environment("bridge", "sessions_dir") or table.get("sessions_dir"),
    )
