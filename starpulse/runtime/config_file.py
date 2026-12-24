"""Finding the config file and reading `[bridge]` from it alone, which loads none of the config model."""

import tomllib
from pathlib import Path

from starpulse.runtime.nats_server import DEFAULT_BOARD, DEFAULT_PORT, Bridge


def discover(path: Path | None) -> Path | None:
    """`path`, else `starpulse.toml` in the working directory when it exists, else None (the defaults). A linked
    `starpulse.toml` resolves to its target, so the files the config names are read from beside the target."""
    if path is None and Path("starpulse.toml").is_file():
        return Path("starpulse.toml").resolve()
    return path


def bridge_settings(path: Path | None) -> Bridge:
    """The `port`, `board`, `sessions_dir` and `contexts_metrics_port` of `[bridge]` in `path`, else their defaults. The rest of the file is not
    validated, which a caller on a hot path (a session's turn end) accepts for the time the config model costs.
    Raises `OSError` or `ValueError` when the file cannot be read or parsed."""
    table = tomllib.loads(path.read_text()).get("bridge", {}) if path else {}
    if not isinstance(table, dict):
        raise ValueError(f"{path}: bridge is not a table")
    return Bridge(
        port=table.get("port", DEFAULT_PORT),
        board=table.get("board", DEFAULT_BOARD),
        sessions_dir=table.get("sessions_dir"),
        contexts_metrics_port=table.get("contexts_metrics_port"),
    )
